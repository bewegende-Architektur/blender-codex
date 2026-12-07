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
    'version': (0, 6, 3), 'blender': (4, 2, 0),
    'location': '3D View > Sidebar > Codex', 'category': '3D View',
}

import json
from decimal import Decimal, InvalidOperation
import os
import queue
import shutil
import signal
import subprocess
import tempfile
import threading
import textwrap
import time
import traceback
from pathlib import Path

import bpy
from bpy.props import StringProperty, EnumProperty, CollectionProperty, IntProperty
from bpy.app.handlers import persistent

_events = queue.Queue()
_job = None
_registered = False
_initialized = False
_session_id = ''
_execution_feedback = 'No generated code has been executed in this conversation.'
_chat_width = 42
_chat_cache = None
_SESSION_TEXT = '.Codex_Session.json'
_CHAT_TEXT = 'Codex_Chat.txt'
_usage_events = queue.Queue()
_usage_job = None
_usage_limits = []
_usage_credits = 'Credits unavailable'
_usage_status = 'Limits not loaded'
_SETTINGS = ('binary', 'model', 'custom_model', 'effort', 'task_mode',
             'output_dir', 'execution_mode')


class Job:
    def __init__(self, execution_mode='REVIEW', session_id='', task_mode='PYTHON', output_dir=''):
        self.execution_mode = execution_mode
        self.session_id = session_id
        self.task_mode = task_mode
        self.output_dir = output_dir
        self.cancel = threading.Event()
        self.process = None
        self.started = time.monotonic()
        self.event_buffer = ''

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


def forward_session_events(job, stream):
    """Tail a separate file descriptor without moving the child's stdout offset."""
    job.event_buffer += stream.read()
    lines = job.event_buffer.split('\n')
    job.event_buffer = lines.pop()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get('type') == 'thread.started'
                and isinstance(event.get('thread_id'), str) and event['thread_id']):
            job.session_id = event['thread_id']
            _events.put((job, 'session', job.session_id))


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
            if job.task_mode == 'FILES':
                Path(job.output_dir).mkdir(parents=True, exist_ok=True)
            args = [binary, 'exec', '--json', '--color', 'never',
                    '--sandbox', 'workspace-write' if job.task_mode == 'FILES' else 'read-only',
                    '--skip-git-repo-check',
                    '-C', job.output_dir if job.task_mode == 'FILES' else tmp,
                    '--output-schema', str(schema),
                    '-o', str(output)]
            args += ['--enable' if job.task_mode == 'FILES' else '--disable', 'image_generation']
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
                with open(Path(tmp) / 'stdout', encoding='utf-8') as event_stream:
                    while job.process.poll() is None:
                        forward_session_events(job, event_stream)
                        if job.cancel.wait(0.1):
                            job.stop()
                        if time.monotonic() - job.started > 600:
                            job.stop()
                            raise RuntimeError('Request timed out after 10 minutes.')
                    forward_session_events(job, event_stream)
                if job.cancel.is_set():
                    return
                if job.process.returncode:
                    err.seek(0)
                    out.seek(0)
                    raise RuntimeError((err.read() + '\n' + out.read())[-6000:])
            if not job.session_id:
                raise RuntimeError('Codex did not return a session ID. Check your CLI version.')
            result = json.loads(output.read_text(encoding='utf-8'))
            if not isinstance(result.get('message'), str) or not isinstance(result.get('code'), str):
                raise ValueError('Invalid response format')
            if job.task_mode == 'ANSWER':
                result['code'] = ''
            compile(result['code'], '<Codex>', 'exec')
            _events.put((job, 'done', result))
    except Exception as exc:
        _events.put((job, 'error', str(exc)))


def text_block(name, body):
    text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    text.clear()
    text.write(body)
    return text


def session_body():
    state = bpy.context.window_manager.codex_state
    return json.dumps({
        'session_id': _session_id, 'execution_feedback': _execution_feedback,
        'settings': {name: getattr(state, name) for name in _SETTINGS},
    })


def persist_session():
    text = text_block(_SESSION_TEXT, session_body())
    text.use_fake_user = True


def persist_session_if_changed():
    text = bpy.data.texts.get(_SESSION_TEXT)
    if not text or text.as_string() != session_body():
        persist_session()


def restore_settings(settings):
    state = bpy.context.window_manager.codex_state
    for name in _SETTINGS:
        prop = state.bl_rna.properties[name]
        value = settings.get(name, prop.default)
        if not isinstance(value, str):
            value = prop.default
        if prop.type == 'ENUM' and value not in prop.enum_items.keys():
            value = prop.default
        setattr(state, name, value)


def append_chat(role, message):
    text = bpy.data.texts.get(_CHAT_TEXT) or bpy.data.texts.new(_CHAT_TEXT)
    text.use_fake_user = True
    text.cursor_set(len(text.lines) - 1, character=len(text.lines[-1].body))
    text.write(f'{role}: {message.strip()}\n\n')
    refresh_chat(follow=True)


def refresh_chat(follow=False):
    global _chat_cache, _chat_width
    # Use the narrowest visible sidebar so lines fit in every open view.
    widths = [region.width for window in bpy.context.window_manager.windows
              for area in window.screen.areas if area.type == 'VIEW_3D'
              for region in area.regions if region.type == 'UI' and region.width > 1]
    scale = bpy.context.preferences.system.ui_scale
    _chat_width = max(12, int((min(widths) / scale - 65) / 7)) if widths else 42
    text = bpy.data.texts.get(_CHAT_TEXT)
    body = text.as_string() if text else ''
    key = (body, _chat_width)
    if key == _chat_cache:
        return
    state = bpy.context.window_manager.codex_state
    previous = state.chat_line
    state.chat_lines.clear()
    for paragraph in body.rstrip().split('\n') if body else ['No messages yet.']:
        for line in textwrap.wrap(paragraph, width=_chat_width) or ['']:
            state.chat_lines.add().body = line
    state.chat_line = len(state.chat_lines) - 1 if follow else min(previous, len(state.chat_lines) - 1)
    _chat_cache = key


@persistent
def restore_session(_unused=None):
    global _session_id, _execution_feedback, _chat_cache, _initialized
    reset_conversation()
    restore_settings({})
    text = bpy.data.texts.get(_SESSION_TEXT)
    if text:
        try:
            data = json.loads(text.as_string())
            if isinstance(data, dict):
                settings = data.get('settings', {})
                if isinstance(settings, dict):
                    restore_settings(settings)
                session_id = data.get('session_id', '')
                feedback = data.get('execution_feedback', _execution_feedback)
                if isinstance(session_id, str):
                    _session_id = session_id
                if isinstance(feedback, str):
                    _execution_feedback = feedback
        except (ValueError, TypeError):
            pass
    _chat_cache = None
    # Keep the most recent response visible when upgrading an older file.
    response = bpy.data.texts.get('Codex_Response.txt')
    if not bpy.data.texts.get(_CHAT_TEXT) and response and response.as_string().strip():
        append_chat('Codex', response.as_string())
    refresh_chat(follow=True)
    _initialized = True


def ensure_initialized():
    if not _initialized:
        restore_session()


@persistent
def save_session(_unused=None):
    global _session_id
    ensure_initialized()
    if _job and _job.session_id:
        _session_id = _job.session_id
    persist_session()


def tick():
    global _job, _session_id, _execution_feedback
    if not _registered:
        return None
    ensure_initialized()
    global _usage_job, _usage_limits, _usage_status, _usage_credits
    while not _usage_events.empty():
        job, lines, credits, error = _usage_events.get_nowait()
        if job is _usage_job:
            _usage_job = None
            if not error:
                _usage_limits = lines
                _usage_credits = credits
            _usage_status = error or ('Updated ' + time.strftime('%H:%M:%S'))
    while not _events.empty():
        job, kind, value = _events.get_nowait()
        if job is not _job:
            continue
        state = bpy.context.window_manager.codex_state
        if kind == 'session':
            _session_id = value
            persist_session()
            continue
        if kind == 'done':
            if job.task_mode == 'ANSWER':
                value = dict(value, code='')
            _execution_feedback = ('Latest generated code has not been applied.' if value['code'].strip()
                                   else 'Latest response contained no scene code.')
            text_block('Codex_Result.py', value['code'])
            text_block('Codex_Response.txt', value['message'])
            append_chat('Codex', value['message'])
            state.status = ('Code ready — apply to scene' if value['code'].strip()
                            else 'Response ready — no scene code returned')
        else:
            text_block('Codex_Response.txt', value)
            append_chat('Error', value)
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
                append_chat('Error', _execution_feedback)
    persist_session_if_changed()
    refresh_chat()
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
    global _job, _session_id, _execution_feedback, _initialized
    _initialized = False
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
        ensure_initialized()
        reset_conversation()
        text_block('Codex_Result.py', '')
        text_block('Codex_Response.txt', '')
        text_block(_CHAT_TEXT, '').use_fake_user = True
        persist_session()
        restore_session()
        context.window_manager.codex_state.status = 'New conversation — ready'
        return {'FINISHED'}


def format_limits(result):
    buckets = result.get('rateLimitsByLimitId')
    if not isinstance(buckets, dict) or not buckets:
        buckets = {'codex': result.get('rateLimits')}
    limits = []
    for key, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        for name in ('primary', 'secondary'):
            window = bucket.get(name)
            if not isinstance(window, dict):
                continue
            used = window.get('usedPercent')
            if not isinstance(used, (int, float)) or isinstance(used, bool):
                continue
            minutes = window.get('windowDurationMins')
            label = {300: '5 hours', 1440: 'Daily', 10080: 'Weekly'}.get(minutes)
            label = label or (f'{minutes} min' if minutes else name.capitalize())
            reset = window.get('resetsAt')
            limits.append({'bucket': bucket.get('limitName') or key, 'window': label,
                           'used': max(0, min(100, used)),
                           'reset': (time.strftime('%I:%M %p on %d %b', time.localtime(reset)).lstrip('0')
                                     if isinstance(reset, (int, float)) else 'Not provided')})
    return limits


def format_credits(result):
    buckets = result.get('rateLimitsByLimitId')
    bucket = buckets.get('codex') if isinstance(buckets, dict) else None
    if not isinstance(bucket, dict):
        bucket = result.get('rateLimits')
    credits = bucket.get('credits') if isinstance(bucket, dict) else None
    if not isinstance(credits, dict):
        return 'Credits unavailable'
    if credits.get('unlimited') is True:
        return 'Unlimited credits'
    balance = credits.get('balance')
    if isinstance(balance, (str, int, float)) and not isinstance(balance, bool):
        try:
            amount = Decimal(str(balance))
            if amount.is_finite() and amount >= 0:
                return f'{int(amount)} credits'
        except InvalidOperation:
            pass
    if credits.get('hasCredits') is False:
        return '0 credits'
    return 'Credits available' if credits.get('hasCredits') is True else 'Credits unavailable'


def usage_worker(job, binary):
    process = None
    watchdog = None
    try:
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen([binary, 'app-server'], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=errors, text=True,
                                       encoding='utf-8', start_new_session=(os.name == 'posix'))
            job.process = process
            if job.cancel.is_set():
                return
            watchdog = threading.Timer(20, job.stop)
            watchdog.start()
            def send(message):
                process.stdin.write(json.dumps(message) + '\n')
                process.stdin.flush()
            send({'id': 0, 'method': 'initialize', 'params': {'clientInfo': {
                'name': 'codex_blender', 'title': 'Codex for Blender', 'version': '0.6.3'}}})
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get('id') not in (0, 1):
                    continue
                if message.get('error'):
                    raise RuntimeError('Status unavailable — check CLI login/version')
                if message.get('id') == 0:
                    send({'method': 'initialized', 'params': {}})
                    send({'id': 1, 'method': 'account/rateLimits/read'})
                elif message.get('id') == 1:
                    result = message.get('result') or {}
                    lines = format_limits(result)
                    credits = format_credits(result)
                    _usage_events.put((job, lines, credits, '' if lines or credits != 'Credits unavailable'
                                       else 'No account status available'))
                    return
            raise RuntimeError('Status unavailable — timeout or CLI exited')
    except Exception:
        _usage_events.put((job, [], '', 'Status unavailable — check CLI login/version or retry'))
    finally:
        if watchdog:
            watchdog.cancel()
        job.stop()
        if process:
            process.wait()
            process.stdin.close()
            process.stdout.close()


class CODEX_OT_refresh_limits(bpy.types.Operator):
    bl_idname = 'codex.refresh_limits'
    bl_label = 'Get Status'
    bl_description = 'Read account limits without sending a chat message or using a model'

    def execute(self, context):
        global _usage_job, _usage_status, _usage_limits
        if _usage_job:
            return {'CANCELLED'}
        binary_path = context.window_manager.codex_state.binary
        binary = shutil.which(bpy.path.abspath(binary_path) if binary_path.startswith('//') else binary_path)
        if not binary:
            self.report({'ERROR'}, 'Codex CLI not found')
            return {'CANCELLED'}
        _usage_job = Job()
        _usage_status = 'Loading status …'
        threading.Thread(target=usage_worker, args=(_usage_job, binary), daemon=True).start()
        return {'FINISHED'}


class CODEX_PG_chat_line(bpy.types.PropertyGroup):
    body: StringProperty()


class CODEX_UL_chat(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.label(text=item.body, translate=False)


class CODEX_PG_state(bpy.types.PropertyGroup):
    prompt: StringProperty(name='Prompt', default='Create a red cube on a ground plane',
                           description='Enter or clicking outside keeps the draft; use Generate to send')
    binary: StringProperty(name='Codex CLI', default='codex')
    model: EnumProperty(name='Model', items=[
        ('DEFAULT', 'Codex default', 'Model from your CLI configuration'),
        ('gpt-6.2-sol', 'GPT-6.2 Sol', ''),
        ('gpt-6.2-astra', 'GPT-6.2 Astra', ''),
        ('CUSTOM', 'Custom model ID', '')], default='DEFAULT')
    custom_model: StringProperty(name='Model ID')
    effort: EnumProperty(name='Reasoning', items=[(x, x.capitalize(), '')
                         for x in ('low', 'medium', 'high', 'xhigh', 'ultra')], default='low')
    task_mode: EnumProperty(name='Mode', items=[
        ('ANSWER', '1 · Answer only', 'Answer questions without applying code or changing the scene'),
        ('PYTHON', '2 · Blender Python', 'Return Python for Blender; Codex cannot create asset files directly'),
        ('FILES', '3 · Python + files', 'Also allow Codex to generate images and files in the output folder'),
    ], default='PYTHON')
    output_dir: StringProperty(name='Output folder', subtype='DIR_PATH', default='//codex_assets/',
                               options=({'PATH_SUPPORTS_BLEND_RELATIVE'}
                                        if bpy.app.version >= (4, 5, 0) else set()),
                               description='Persistent folder for generated images and other assets')
    execution_mode: EnumProperty(name='Execution', items=[
        ('IMMEDIATE', 'Run immediately', 'Apply generated Python as soon as the response arrives'),
        ('REVIEW', 'Review first', 'Review generated Python and apply it manually'),
    ], default='IMMEDIATE')
    status: StringProperty(default='Ready')
    chat_lines: CollectionProperty(type=CODEX_PG_chat_line)
    chat_line: IntProperty(default=0, min=0)


class CODEX_OT_send(bpy.types.Operator):
    bl_idname = 'codex.send'
    bl_label = 'Send to Codex'

    def execute(self, context):
        global _job
        ensure_initialized()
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
        output_dir = ''
        if s.task_mode == 'FILES':
            if not s.output_dir.strip():
                self.report({'ERROR'}, 'Choose an output folder for generated files.')
                return {'CANCELLED'}
            if not bpy.data.filepath and (s.output_dir.startswith('//')
                    or not os.path.isabs(os.path.expanduser(s.output_dir))):
                self.report({'ERROR'}, 'Save the Blender file first or choose an absolute output folder.')
                return {'CANCELLED'}
            output_dir = str(Path(bpy.path.abspath(os.path.expanduser(s.output_dir))).resolve())
        instructions = {
            'ANSWER': ('Answer only. Do not modify the scene, create files, run commands, or invoke '
                       'tools that change anything. Always return empty code. You may discuss Python '
                       'in the message, but it will not be executed.'),
            'PYTHON': ('Return executable bpy Python for requested scene changes. Do not run commands '
                       'or create/change files yourself. Do not access network or files from generated '
                       'code unless explicitly requested.'),
            'FILES': ('You may use tools to create requested images and other asset files. '
                      'Keep deliverable files in the output folder: ' + json.dumps(output_dir) + '. '
                      'Use the actual image generation tool for AI-image requests; do not silently '
                      'substitute procedural drawings. If the tool is unavailable, explain this clearly. '
                      'Use absolute paths to generated assets in Blender code. When applying image '
                      'textures, pack loaded images into the blend file. Do not modify unrelated files. '
                      'Do not change the live Blender scene yourself; return bpy Python for that. '
                      'List created asset paths in the message. Return empty code when only files '
                      'or advice were requested.'),
        }
        prompt = ('You are a Blender assistant. Return a JSON object with message '
                  '(explanation for the user) and code (executable bpy Python, no markdown; '
                  'empty when no scene changes are requested). '
                  'Current request mode: ' + s.task_mode + '. These mode instructions override '
                  'instructions from earlier turns. ' + instructions[s.task_mode] + ' '
                  'Any returned code will run inside the current Blender scene. '
                  'Preserve existing objects unless asked to remove them. For creation requests '
                  'in a Python mode return code that actually creates the objects. For colored '
                  'objects set both material.diffuse_color and the Principled BSDF Base Color. '
                  'Select created objects. For advice only, return empty code. '
                  'Scene snapshot: ' + json.dumps(scene) +
                  '\nExecution feedback (scene may also have been edited manually): ' +
                  _execution_feedback + '\nUser request: ' + s.prompt)
        text_block('Codex_Result.py', '')
        text_block('Codex_Response.txt', '')
        previous_chat = bpy.data.texts.get(_CHAT_TEXT)
        if not _session_id and previous_chat and previous_chat.as_string().strip():
            # Keep orphaned display history, but do not present it as model context.
            previous_chat.name = 'Codex_Chat_Previous.txt'
        append_chat('You', s.prompt)
        _job = Job(s.execution_mode, _session_id, s.task_mode, output_dir)
        s.prompt = ''
        s.status = 'Codex is working …'
        threading.Thread(target=worker, args=(_job, binary, model, s.effort, prompt), daemon=True).start()
        return {'FINISHED'}


class CODEX_OT_cancel(bpy.types.Operator):
    bl_idname = 'codex.cancel'
    bl_label = 'Cancel'

    def execute(self, context):
        global _job
        global _session_id
        if _job:
            _job.stop()
            if _job.session_id:
                _session_id = _job.session_id
                persist_session()
            _job = None
        append_chat('System', 'Request cancelled.')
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
        if (context.window_manager.codex_state.task_mode == 'ANSWER'
                or _job or not text or not text.as_string().strip()):
            return {'CANCELLED'}
        try:
            exec(compile(text.as_string(), text.name, 'exec'), {'bpy': bpy, '__name__': '__main__'})
        except Exception as exc:
            _execution_feedback = 'Execution failed (partial scene changes possible):\n' + traceback.format_exc()[-6000:]
            text_block('Codex_Response.txt', traceback.format_exc())
            append_chat('Error', _execution_feedback)
            persist_session()
            self.report({'ERROR'}, str(exc))
            context.window_manager.codex_state.status = 'Python error — open response for details'
            # FINISHED preserves undo for partial scene changes.
            return {'FINISHED'}
        _execution_feedback = 'Latest generated code was applied successfully.'
        persist_session()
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
        col.label(text='Active session' if _session_id else 'New session')
        if _session_id:
            col.operator('codex.new_conversation', icon='ADD')
        layout.template_list('CODEX_UL_chat', '', s, 'chat_lines', s, 'chat_line',
                             rows=10, maxrows=10)
        col = layout.column()
        col.enabled = _job is None
        col.prop(s, 'prompt', text='')
        col.prop(s, 'task_mode')
        if s.task_mode == 'FILES':
            col.prop(s, 'output_dir')
        col.prop(s, 'model')
        if s.model == 'CUSTOM':
            col.prop(s, 'custom_model')
        col.prop(s, 'effort')
        col.prop(s, 'binary')
        if s.task_mode != 'ANSWER':
            col.prop(s, 'execution_mode')
        col.operator('codex.send', text=('Ask Codex' if s.task_mode == 'ANSWER'
                                       else 'Generate and run' if s.execution_mode == 'IMMEDIATE'
                                       else 'Generate for review'), icon='PLAY')
        if _job:
            layout.operator('codex.cancel', icon='CANCEL')
        box = layout.box()
        has_status = bool(_usage_limits) or _usage_credits != 'Credits unavailable'
        if has_status:
            box.label(text='Local background server')
            model = (s.custom_model if s.model == 'CUSTOM' else
                     s.bl_rna.properties['model'].enum_items[s.model].name)
            for line in textwrap.wrap(f'{model} (reasoning {s.effort})', width=_chat_width):
                box.label(text=line, translate=False)
            for limit in _usage_limits:
                group = box.column(align=True)
                if limit['bucket'] != 'codex':
                    group.label(text=limit['bucket'], translate=False)
                row = group.row(align=True)
                bar = row.split(factor=0.72)
                remaining = 100 - limit['used']
                bar.progress(factor=remaining / 100, type='BAR', text=' ')
                bar.label(text=f"{remaining:g}% left", translate=False)
                reset = group.row()
                reset.enabled = False
                reset.label(text=f"(resets {limit['reset']})", translate=False)
            box.label(text=_usage_credits, translate=False)
        if (_usage_status != 'Limits not loaded' and
                not _usage_status.startswith('Updated ')):
            for line in textwrap.wrap(_usage_status, width=_chat_width):
                box.label(text=line, translate=False)
        row = box.row()
        row.enabled = _usage_job is None
        row.operator('codex.refresh_limits',
                     text='Refresh Status' if has_status else 'Get Status',
                     icon='FILE_REFRESH')
        if s.task_mode != 'ANSWER' and s.execution_mode == 'REVIEW':
            layout.operator('codex.open_text', text='Review Python', icon='FILE_SCRIPT')
            row = layout.row()
            text = bpy.data.texts.get('Codex_Result.py')
            row.enabled = _job is None and bool(text and text.as_string().strip())
            row.scale_y = 1.5
            row.operator('codex.apply', text='Apply to scene', icon='CHECKMARK')


classes = (CODEX_OT_refresh_limits, CODEX_PG_chat_line, CODEX_UL_chat, CODEX_PG_state, CODEX_OT_new_conversation, CODEX_OT_send, CODEX_OT_cancel, CODEX_OT_open, CODEX_OT_apply, CODEX_PT_panel)


def register():
    global _registered, _initialized
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.codex_state = bpy.props.PointerProperty(type=CODEX_PG_state)
    # register() runs under Blender's RestrictData: defer all file reads to tick().
    _initialized = False
    bpy.app.handlers.load_pre.append(reset_conversation)
    bpy.app.handlers.load_post.append(restore_session)
    bpy.app.handlers.save_pre.append(save_session)
    _registered = True
    bpy.app.timers.register(tick, first_interval=0.25, persistent=True)


def unregister():
    global _registered, _usage_job
    if _usage_job:
        _usage_job.stop()
        _usage_job = None
    _registered = False
    for handlers, callback in ((bpy.app.handlers.load_pre, reset_conversation),
                               (bpy.app.handlers.load_post, restore_session),
                               (bpy.app.handlers.save_pre, save_session)):
        if callback in handlers:
            handlers.remove(callback)
    reset_conversation()
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    del bpy.types.WindowManager.codex_state
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    register()
