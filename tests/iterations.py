# SPDX-License-Identifier: GPL-3.0-or-later
"""blender --background --factory-startup --python-exit-code 1 --python tests/iterations.py"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy
import codex_blender as addon
from codex_blender.scene_info import query_scene

addon.register()
addon.tick()
s = bpy.context.window_manager.codex_state
assert not s.allow_iterations and s.max_iterations == 5
s.allow_iterations = True
s.execution_mode = 'IMMEDIATE'
# Query actual geometry/UVs and material graph, preserving the scene.
cube = bpy.data.objects['Cube']
material = bpy.data.materials.new('LoopMaterial')
material.use_nodes = True
cube.data.materials.append(material)
queries = [{'kind': kind, 'object': 'Cube', 'offset': 0, 'limit': 200}
           for kind in ('object', 'mesh', 'materials', 'images')]
info = query_scene(queries)
assert not any('error' in item for item in info), info
assert len(info[1]['data']['vertices']) == 8
assert info[1]['data']['uv_layers']
assert info[2]['data']['materials'][0]['nodes']
assert query_scene([{'kind': 'mesh', 'object': 'Missing'}])[0]['error']
assert query_scene([{'kind': '__import__', 'object': ''}])[0]['error']
assert len(query_scene(queries * 3)) == 11


def wait_for(condition, timeout=15):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.03)
        addon.tick()
    assert condition(), s.status


with tempfile.TemporaryDirectory() as tmp:
    fake = Path(tmp) / 'fake-codex'
    counter = Path(tmp) / 'round'
    fake.write_text('''#!/usr/bin/env python3
import json, pathlib, sys, time
root = pathlib.Path(__file__).parent
counter = root / 'round'
n = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(n))
mode = (root / 'scenario').read_text()
prompt = sys.stdin.read()
assert 'bounded Blender feedback harness' in prompt
schema = json.loads(pathlib.Path(sys.argv[sys.argv.index('--output-schema')+1]).read_text())
assert 'action' in schema['required']
context = json.loads((pathlib.Path(sys.argv[sys.argv.index('--output-schema')+1]).parent / 'scene_context.json').read_text())
if n > 1:
    assert 'resume' in sys.argv
print(json.dumps({'type': 'thread.started', 'thread_id': '33333333-3333-4333-8333-333333333333'}), flush=True)
result = {'message': 'Round ' + str(n), 'action': 'done', 'code': '', 'requests': []}
query = {'kind': 'mesh', 'object': 'Cube', 'offset': 0, 'limit': 20}
if mode == 'repair':
    if n == 1:
        result.update(action='inspect', requests=[query])
    elif n == 2:
        assert len(context['query_results'][0]['data']['vertices']) == 8
        result.update(action='execute', code="bpy.context.scene['partial'] = 1; raise RuntimeError('repair-me')")
    elif n == 3:
        assert 'repair-me' in context['execution_feedback']
        result.update(action='execute', code="assert bpy.context.scene['partial'] == 1; bpy.context.scene['repaired'] = True")
    elif n == 4:
        assert 'applied successfully' in context['execution_feedback']
    else:
        raise AssertionError('Too many rounds')
elif mode == 'limit':
    result.update(action='inspect', requests=[query])
elif mode == 'review':
    if n == 1:
        result.update(action='execute', code="bpy.context.scene['review_applied'] = True")
    elif n == 2:
        assert 'applied successfully' in context['execution_feedback']
    else:
        raise AssertionError('Unexpected round')
elif mode == 'cancel':
    if n == 1:
        result.update(action='inspect', requests=[query])
    else:
        time.sleep(30)
        result.update(action='execute', code="bpy.context.scene['must_not_execute'] = True")
elif mode == 'answer':
    if n == 1:
        result.update(action='inspect', requests=[query])
    else:
        assert context['query_results'][0]['data']['uv_layers']
elif mode == 'bad_answer':
    result.update(action='execute', code="bpy.context.scene['must_not_execute'] = True")
pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(result))
''')
    fake.chmod(0o755)
    s.binary = str(fake)

    def scenario(name, limit=5, execution='IMMEDIATE', task='PYTHON'):
        bpy.ops.codex.new_conversation()
        counter.unlink(missing_ok=True)
        (Path(tmp) / 'scenario').write_text(name)
        s.allow_iterations = True
        s.max_iterations = limit
        s.execution_mode = execution
        s.task_mode = task
        s.prompt = 'Inspect the cube and complete this task'
        assert bpy.ops.codex.send() == {'FINISHED'}
        assert s.prompt == ''

    scenario('repair')
    captured = addon._job
    s.allow_iterations = False
    s.max_iterations = 1
    wait_for(lambda: addon._job is None)
    assert captured.iteration == 4 and counter.read_text() == '4'
    assert bpy.context.scene['repaired']
    assert 'finished after 4' in s.status

    scenario('limit', limit=2)
    wait_for(lambda: addon._job is None)
    assert counter.read_text() == '2'
    assert 'limit reached' in s.status

    scenario('review', execution='REVIEW')
    wait_for(lambda: addon._job is not None and addon._job.awaiting_review)
    for _ in range(5):
        time.sleep(0.03)
        addon.tick()
    assert counter.read_text() == '1'
    assert 'review_applied' not in bpy.context.scene
    assert bpy.ops.codex.apply() == {'FINISHED'}
    wait_for(lambda: addon._job is None)
    assert bpy.context.scene['review_applied'] and counter.read_text() == '2'

    # The final permitted code step still requires review, then stops at the limit.
    del bpy.context.scene['review_applied']
    scenario('review', limit=1, execution='REVIEW')
    wait_for(lambda: addon._job is not None and addon._job.awaiting_review)
    assert bpy.ops.codex.apply() == {'FINISHED'}
    assert addon._job is None and counter.read_text() == '1'
    assert bpy.context.scene['review_applied'] and 'limit reached' in s.status

    # Errors in review mode must pause for another review before applying the repair.
    scenario('repair', execution='REVIEW')
    wait_for(lambda: addon._job is not None and addon._job.awaiting_review)
    assert counter.read_text() == '2'
    assert bpy.ops.codex.apply() == {'FINISHED'}
    wait_for(lambda: addon._job is not None and addon._job.awaiting_review)
    assert counter.read_text() == '3'
    assert bpy.ops.codex.apply() == {'FINISHED'}
    wait_for(lambda: addon._job is None)
    assert counter.read_text() == '4'

    # Cancelling pending review must not execute it or continue the loop.
    del bpy.context.scene['review_applied']
    scenario('review', execution='REVIEW')
    wait_for(lambda: addon._job is not None and addon._job.awaiting_review)
    bpy.ops.codex.cancel()
    assert addon._job is None and counter.read_text() == '1'
    assert bpy.ops.codex.apply() == {'CANCELLED'}
    addon.tick()
    assert 'review_applied' not in bpy.context.scene

    scenario('cancel')
    wait_for(lambda: counter.exists() and counter.read_text() == '2')
    job = addon._job
    bpy.ops.codex.cancel()
    wait_for(lambda: job.process is None or job.process.poll() is not None)
    addon.tick()
    assert addon._job is None and 'must_not_execute' not in bpy.context.scene

    scenario('answer', task='ANSWER')
    wait_for(lambda: addon._job is None)
    assert counter.read_text() == '2'
    scenario('bad_answer', task='ANSWER')
    wait_for(lambda: addon._job is None)
    assert 'must_not_execute' not in bpy.context.scene
    assert 'Error' in s.status

    # Loop preferences survive a fresh Blender process, but tasks never auto-restart.
    s.allow_iterations = True
    s.max_iterations = 7
    saved = Path(tmp) / 'loop-settings.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    check = Path(tmp) / 'check.py'
    check.write_text("""import sys, bpy
sys.path.insert(0, %r)
import codex_blender as addon
addon.register()
addon.tick()
s = bpy.context.window_manager.codex_state
assert s.allow_iterations is True and s.max_iterations == 7
assert addon._job is None
addon.unregister()
print('LOOP_PERSISTENCE_OK')
""" % str(Path(__file__).resolve().parents[1]))
    result = subprocess.run([bpy.app.binary_path, '--background', '--factory-startup', str(saved),
                             '--python-exit-code', '1', '--python', str(check)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'LOOP_PERSISTENCE_OK' in result.stdout
    addon.unregister()
    addon.register()
    addon.tick()
    s = bpy.context.window_manager.codex_state
    assert s.allow_iterations is True and s.max_iterations == 7
    assert addon._job is None
addon.unregister()
print('CODEX_ITERATIONS_OK')
