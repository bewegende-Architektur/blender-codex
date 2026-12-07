# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 bewegende Architektur e.U.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

bl_info = {
    'name': 'Codex for Blender — Prototype', 'author': 'Codex & bewegende Architektur e.U.',
    'description': 'A lightweight Blender sidebar for Codex CLI. Prompt with scene context, inspect the generated Python, and apply it to your scene.',
    'version': (0, 3, 0), 'blender': (4, 2, 0),
    'location': '3D View > Sidebar > Codex', 'category': '3D View',
}

import json
import os
import queue
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import traceback
from pathlib import Path

import bpy
from bpy.props import StringProperty, EnumProperty
from bpy.app.handlers import persistent

_events = queue.Queue()
_job = None
_registered = False
_session_id = ''
_execution_feedback = 'No generated code has been executed in this conversation.'


class Job:
    def __init__(self, execution_mode='REVIEW', session_id=''):
        self.execution_mode = execution_mode
        self.session_id = session_id
        self.cancel = threading.Event()
        self.process = None
        self.started = time.monotonic()

    def stop(self):
        self.cancel.set()
        p = self.process
        if p and p.poll() is None:
            try:
                if os.name == 'posix':
                    os.killpg(p.pid, signal.SIGKILL)
                else:
                    p.kill()
            except ProcessLookupError:
                pass


def worker(job, binary, model, effort, prompt):
    """No Blender API access from this thread."""
    try:
        with tempfile.TemporaryDirectory(prefix='blender-codex-') as tmp:
            schema = Path(tmp) / 'schema.json'
            output = Path(tmp) / 'answer.json'
            schema.write_text(json.dumps({
                'type': 'object', 'properties': {
                    'message': {'type': 'string'}, 'code': {'type': 'string'}},
                'required': ['message', 'code'], 'additionalProperties': False,
            }))
            args = [binary, 'exec', '--json', '--color', 'never',
                    '--sandbox', 'read-only', '--skip-git-repo-check',
                    '-C', tmp, '--output-schema', str(schema),
                    '-o', str(output)]
            if model:
                args += ['--model', model]
            args += ['-c', 'model_reasoning_effort=' + json.dumps(effort)]
            if job.session_id:
                args += ['resume', job.session_id]
            args += ['-']
            # Files prevent pipe deadlocks, including large prompts and stderr.
            with open(Path(tmp) / 'input', 'w+', encoding='utf-8') as inp, \
                 open(Path(tmp) / 'stdout', 'w+', encoding='utf-8') as out, \
                 open(Path(tmp) / 'stderr', 'w+', encoding='utf-8') as err:
                inp.write(prompt)
                inp.seek(0)
                if job.cancel.is_set():
                    return
                job.process = subprocess.Popen(args, stdin=inp, stdout=out, stderr=err,
                                               start_new_session=(os.name == 'posix'))
                while job.process.poll() is None:
                    if job.cancel.wait(0.1):
                        job.stop()
                    if time.monotonic() - job.started > 600:
                        job.stop()
                        raise RuntimeError('Request timed out after 10 minutes.')
                if job.cancel.is_set():
                    return
                out.seek(0)
                for line in out:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get('type') == 'thread.started' and event.get('thread_id'):
                        job.session_id = event['thread_id']
                        _events.put((job, 'session', job.session_id))
                if job.process.returncode:
                    err.seek(0)
                    out.seek(0)
                    raise RuntimeError((err.read() + '\n' + out.read())[-6000:])
            if not job.session_id:
                raise RuntimeError('Codex did not return a session ID. Check your CLI version.')
            result = json.loads(output.read_text(encoding='utf-8'))
            if not isinstance(result.get('message'), str) or not isinstance(result.get('code'), str):
                raise ValueError('Invalid response format')
            compile(result['code'], '<Codex>', 'exec')
            _events.put((job, 'done', result))
    except Exception as exc:
        _events.put((job, 'error', str(exc)))


def text_block(name, body):
    text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    text.clear()
    text.write(body)
    return text


def tick():
    global _job, _session_id, _execution_feedback
    if not _registered:
        return None
    while not _events.empty():
        job, kind, value = _events.get_nowait()
        if job is not _job:
            continue
        state = bpy.context.window_manager.codex_state
        if kind == 'session':
            _session_id = value
            continue
        if kind == 'done':
            _execution_feedback = ('Latest generated code has not been applied.' if value['code'].strip()
                                   else 'Latest response contained no scene code.')
            text_block('Codex_Result.py', value['code'])
            text_block('Codex_Response.txt', value['message'])
            state.status = ('Code ready — apply to scene' if value['code'].strip()
                            else 'Response ready — no scene code returned')
        else:
            text_block('Codex_Response.txt', value)
            state.status = 'Error — open response for details'
        _job = None
        if kind == 'done' and value['code'].strip() and job.execution_mode == 'IMMEDIATE':
            # Run on Blender's main thread with a 3D View context, even if the
            # user switched editors while waiting for the response.
            try:
                run_in_viewport()
            except Exception:
                text_block('Codex_Response.txt', traceback.format_exc())
                state.status = 'Execution error — open response for details'
                _execution_feedback = traceback.format_exc()[-6000:]
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
    return 0.25


def run_in_viewport():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                if region:
                    with bpy.context.temp_override(window=window, area=area, region=region):
                        return bpy.ops.codex.apply('EXEC_DEFAULT', not bpy.app.background)
    return bpy.ops.codex.apply('EXEC_DEFAULT', not bpy.app.background)


@persistent
def reset_conversation(_unused=None):
    global _job, _session_id, _execution_feedback
    if _job:
        _job.stop()
        _job = None
    _session_id = ''
    _execution_feedback = 'No generated code has been executed in this conversation.'


class CODEX_OT_new_conversation(bpy.types.Operator):
    bl_idname = 'codex.new_conversation'
    bl_label = 'New conversation'
    bl_description = 'Start a fresh conversation; previous Codex session files are kept'

    def execute(self, context):
        if _job:
            return {'CANCELLED'}
        reset_conversation()
        text_block('Codex_Result.py', '')
        text_block('Codex_Response.txt', '')
        context.window_manager.codex_state.status = 'New conversation — ready'
        return {'FINISHED'}


class CODEX_PG_state(bpy.types.PropertyGroup):
    prompt: StringProperty(name='Prompt', default='Create a red cube on a ground plane')
    binary: StringProperty(name='Codex CLI', default='codex')
    model: EnumProperty(name='Model', items=[
        ('DEFAULT', 'Codex default', 'Model from your CLI configuration'),
        ('gpt-6.2-sol', 'GPT-6.2 Sol', ''),
        ('gpt-6.2-astra', 'GPT-6.2 Astra', ''),
        ('CUSTOM', 'Custom model ID', '')], default='DEFAULT')
    custom_model: StringProperty(name='Model ID')
    effort: EnumProperty(name='Reasoning', items=[(x, x.capitalize(), '')
                         for x in ('low', 'medium', 'high', 'xhigh', 'ultra')], default='low')
    execution_mode: EnumProperty(name='Execution', items=[
        ('IMMEDIATE', 'Run immediately', 'Apply generated Python as soon as the response arrives'),
        ('REVIEW', 'Review first', 'Review generated Python and apply it manually'),
    ], default='IMMEDIATE')
    status: StringProperty(default='Ready')


class CODEX_OT_send(bpy.types.Operator):
    bl_idname = 'codex.send'
    bl_label = 'Send to Codex'

    def execute(self, context):
        global _job
        s = context.window_manager.codex_state
        if _job:
            return {'CANCELLED'}
        binary = shutil.which(bpy.path.abspath(s.binary) if s.binary.startswith('//') else s.binary)
        model = s.custom_model.strip() if s.model == 'CUSTOM' else ('' if s.model == 'DEFAULT' else s.model)
        if not binary or not s.prompt.strip() or (s.model == 'CUSTOM' and not model):
            self.report({'ERROR'}, 'CLI-Pfad, Prompt und Model ID prüfen.')
            return {'CANCELLED'}
        scene = {'blender': bpy.app.version_string, 'mode': context.mode,
                 'active': context.active_object.name if context.active_object else None,
                 'objects': [{'name': o.name, 'type': o.type,
                              'location': list(o.location), 'selected': o.select_get()}
                             for o in list(context.scene.objects)[:200]]}
        prompt = ('You are a Blender Python assistant. Return a JSON object with message '
                  '(English explanation) and code (executable bpy Python, no markdown). '
                  'The code will run inside the current Blender scene. '
                  'Do not run commands or change files yourself. Do not access network or files '
                  'from generated code unless explicitly requested. Preserve existing objects '
                  'unless asked to remove them. For creation requests return code that actually creates '
                  'the objects. For colored objects set both material.diffuse_color and the '
                  'Principled BSDF Base Color. Select created objects. '
                  'For advice only, return empty code. '
                  'Scene snapshot: ' + json.dumps(scene) +
                  '\nExecution feedback (scene may also have been edited manually): ' +
                  _execution_feedback + '\nUser request: ' + s.prompt)
        text_block('Codex_Result.py', '')
        text_block('Codex_Response.txt', '')
        _job = Job(s.execution_mode, _session_id)
        s.status = 'Codex is working …'
        threading.Thread(target=worker, args=(_job, binary, model, s.effort, prompt), daemon=True).start()
        return {'FINISHED'}


class CODEX_OT_cancel(bpy.types.Operator):
    bl_idname = 'codex.cancel'
    bl_label = 'Cancel'

    def execute(self, context):
        global _job
        if _job:
            _job.stop()
            _job = None
        context.window_manager.codex_state.status = 'Cancelled'
        return {'FINISHED'}


class CODEX_OT_open(bpy.types.Operator):
    bl_idname = 'codex.open_text'
    bl_label = 'Open code'
    name: StringProperty(default='Codex_Result.py')

    def execute(self, context):
        text = bpy.data.texts.get(self.name)
        if text:
            context.area.type = 'TEXT_EDITOR'
            context.area.spaces.active.text = text
        return {'FINISHED'}


class CODEX_OT_apply(bpy.types.Operator):
    bl_idname = 'codex.apply'
    bl_label = 'Apply Python to scene'
    bl_description = 'Runs Codex_Result.py with full Blender Python permissions'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        global _execution_feedback
        text = bpy.data.texts.get('Codex_Result.py')
        if _job or not text or not text.as_string().strip():
            return {'CANCELLED'}
        try:
            exec(compile(text.as_string(), text.name, 'exec'), {'bpy': bpy, '__name__': '__main__'})
        except Exception as exc:
            _execution_feedback = 'Execution failed (partial scene changes possible):\n' + traceback.format_exc()[-6000:]
            text_block('Codex_Response.txt', traceback.format_exc())
            self.report({'ERROR'}, str(exc))
            context.window_manager.codex_state.status = 'Python error — open response for details'
            # FINISHED preserves undo for partial scene changes.
            return {'FINISHED'}
        _execution_feedback = 'Latest generated code was applied successfully.'
        context.window_manager.codex_state.status = 'Applied to scene'
        return {'FINISHED'}


class CODEX_PT_panel(bpy.types.Panel):
    bl_label = 'Codex · Blender'
    bl_idname = 'CODEX_PT_panel'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Codex'

    def draw(self, context):
        layout = self.layout
        s = context.window_manager.codex_state
        col = layout.column()
        col.enabled = _job is None
        col.label(text='Conversation active' if _session_id else 'New conversation')
        col.operator('codex.new_conversation', icon='ADD')
        col.prop(s, 'prompt', text='')
        col.prop(s, 'model')
        if s.model == 'CUSTOM':
            col.prop(s, 'custom_model')
        col.prop(s, 'effort')
        col.prop(s, 'binary')
        col.prop(s, 'execution_mode')
        col.operator('codex.send', text=('Generate and run' if s.execution_mode == 'IMMEDIATE'
                                       else 'Generate for review'), icon='PLAY')
        if _job:
            layout.operator('codex.cancel', icon='CANCEL')
        if s.execution_mode == 'REVIEW':
            layout.operator('codex.open_text', text='Review Python', icon='FILE_SCRIPT')
            row = layout.row()
            text = bpy.data.texts.get('Codex_Result.py')
            row.enabled = _job is None and bool(text and text.as_string().strip())
            row.scale_y = 1.5
            row.operator('codex.apply', text='Apply to scene', icon='CHECKMARK')


classes = (CODEX_PG_state, CODEX_OT_new_conversation, CODEX_OT_send, CODEX_OT_cancel, CODEX_OT_open, CODEX_OT_apply, CODEX_PT_panel)


def register():
    global _registered
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.codex_state = bpy.props.PointerProperty(type=CODEX_PG_state)
    reset_conversation()
    bpy.app.handlers.load_pre.append(reset_conversation)
    _registered = True
    bpy.app.timers.register(tick, first_interval=0.25, persistent=True)


def unregister():
    global _registered
    _registered = False
    if reset_conversation in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(reset_conversation)
    reset_conversation()
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    del bpy.types.WindowManager.codex_state
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    register()
