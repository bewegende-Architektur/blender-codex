# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with blender --background --python tests/smoke.py."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy
import codex_blender as addon

addon.register()
s = bpy.context.window_manager.codex_state
assert s.effort == 'low'
assert s.execution_mode == 'IMMEDIATE'
s.execution_mode = 'REVIEW'
with tempfile.TemporaryDirectory() as tmp:
    fake = Path(tmp) / 'fake-codex'
    fake.write_text('''#!/usr/bin/env python3
import json, sys, pathlib
assert 'read-only' in sys.argv
prompt = sys.stdin.read()
assert 'Scene snapshot:' in prompt
assert '--ephemeral' not in sys.argv
marker = pathlib.Path(__file__).with_name('called')
if marker.exists():
    assert sys.argv[sys.argv.index('resume')+1] == '11111111-1111-4111-8111-111111111111'
    assert 'applied successfully' in prompt
else:
    assert 'resume' not in sys.argv
    marker.touch()
print(json.dumps({'type': 'thread.started', 'thread_id': '11111111-1111-4111-8111-111111111111'}))
pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps({
'message': 'Test cube created',
'code': "bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = 'CodexSmoke'"}))
''')
    fake.chmod(0o755)
    s.binary = str(fake)
    assert bpy.ops.codex.send() == {'FINISHED'}
    deadline = time.monotonic() + 15
    while addon._job and time.monotonic() < deadline:
        time.sleep(0.05)
        addon.tick()
    assert addon._job is None
    assert addon._session_id == '11111111-1111-4111-8111-111111111111'
    assert 'Test cube' in bpy.data.texts['Codex_Response.txt'].as_string()
    assert bpy.data.objects.get('CodexSmoke') is None
    assert bpy.ops.codex.apply() == {'FINISHED'}
    assert bpy.data.objects.get('CodexSmoke')
    # Immediate mode applies without a manual action. Mode is captured at send.
    bpy.data.objects.remove(bpy.data.objects['CodexSmoke'], do_unlink=True)
    s.execution_mode = 'IMMEDIATE'
    bpy.ops.codex.send()
    s.execution_mode = 'REVIEW'
    deadline = time.monotonic() + 15
    while addon._job and time.monotonic() < deadline:
        time.sleep(0.05)
        addon.tick()
    assert addon._job is None
    assert bpy.data.objects.get('CodexSmoke')
    assert s.status == 'Applied to scene'
    assert bpy.ops.codex.new_conversation() == {'FINISHED'}
    assert addon._session_id == ''
    assert not bpy.data.texts['Codex_Result.py'].as_string()
    (Path(tmp) / 'called').unlink()
    # Empty answers must not execute stale code.
    job = addon.Job('IMMEDIATE')
    addon._job = job
    addon._events.put((job, 'done', {'message': 'Advice only', 'code': ''}))
    addon.tick()
    assert s.status == 'Response ready — no scene code returned'
    # Nonzero exit produces useful diagnostics rather than stale executable code.
    fake.write_text('#!/usr/bin/env python3\nimport sys\nsys.stderr.write("test failure")\nsys.exit(1)\n')
    bpy.ops.codex.send()
    deadline = time.monotonic() + 15
    while addon._job and time.monotonic() < deadline:
        time.sleep(0.05)
        addon.tick()
    assert 'test failure' in bpy.data.texts['Codex_Response.txt'].as_string()
    assert not bpy.data.texts['Codex_Result.py'].as_string()
    fake.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n')
    bpy.ops.codex.send()
    job = addon._job
    time.sleep(0.2)
    bpy.ops.codex.cancel()
    time.sleep(0.2)
    assert addon._job is None
    assert job.cancel.is_set()
    if job.process:
        assert job.process.poll() is not None
addon._session_id = 'old-session'
addon.reset_conversation()
assert addon._session_id == ''
assert addon.reset_conversation in bpy.app.handlers.load_pre
addon.unregister()
assert addon.reset_conversation not in bpy.app.handlers.load_pre
addon.register()
addon.unregister()
print('CODEX_SMOKE_OK')
