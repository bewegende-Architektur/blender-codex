# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with blender --background --python tests/smoke.py."""
import sys
import subprocess
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy
import codex_blender as addon
from _bpy_restrict_state import RestrictBlend

with RestrictBlend():
    addon.register()
assert addon._registered and not addon._initialized
assert bpy.app.timers.is_registered(addon.tick)
addon.tick()
assert addon._initialized
s = bpy.context.window_manager.codex_state
assert s.effort == 'low'
assert s.execution_mode == 'IMMEDIATE'
assert s.task_mode == 'PYTHON'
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
    addon.text_block(addon._CHAT_TEXT, 'Old display-only conversation')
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
    chat = bpy.data.texts['Codex_Chat.txt'].as_string()
    assert 'You: ' in chat and 'Codex: Test cube created' in chat
    assert 'Old display-only' not in chat
    assert 'Old display-only' in bpy.data.texts['Codex_Chat_Previous.txt'].as_string()
    assert s.chat_lines and s.chat_line == len(s.chat_lines) - 1
    # Save the file, restart the add-on, and reopen it in a fresh Blender process.
    saved = Path(tmp) / 'session.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    addon.unregister()
    with RestrictBlend():
        addon.register()
    addon.tick()
    s = bpy.context.window_manager.codex_state
    s.binary = str(fake)
    s.execution_mode = 'REVIEW'
    assert addon._session_id == '11111111-1111-4111-8111-111111111111'
    assert addon._execution_feedback == 'Latest generated code was applied successfully.'
    check = Path(tmp) / 'check_saved.py'
    check.write_text("""import sys, bpy
sys.path.insert(0, %r)
import codex_blender as addon
from _bpy_restrict_state import RestrictBlend
with RestrictBlend():
    addon.register()
addon.tick()
assert addon._session_id == '11111111-1111-4111-8111-111111111111'
assert addon._execution_feedback == 'Latest generated code was applied successfully.'
assert 'Codex: Test cube created' in bpy.data.texts['Codex_Chat.txt'].as_string()
assert bpy.context.window_manager.codex_state.chat_lines
bpy.ops.wm.read_homefile(use_empty=True)
assert addon._session_id == ''
assert 'Codex_Chat.txt' not in bpy.data.texts
bpy.ops.wm.open_mainfile(filepath=%r)
assert addon._session_id == '11111111-1111-4111-8111-111111111111'
assert bpy.context.window_manager.codex_state.chat_lines
bpy.ops.codex.new_conversation()
assert addon._session_id == ''
assert not bpy.data.texts['Codex_Chat.txt'].as_string()
addon.restore_session()
assert addon._session_id == ''
addon.unregister()
print('CODEX_PERSISTENCE_OK')
""" % (str(Path(__file__).resolve().parents[1]), str(saved)))
    verified = subprocess.run([bpy.app.binary_path, '--background', '--factory-startup',
                               str(saved), '--python-exit-code', '1', '--python', str(check)],
                              capture_output=True, text=True, timeout=30)
    assert verified.returncode == 0, verified.stdout + verified.stderr
    assert 'CODEX_PERSISTENCE_OK' in verified.stdout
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
    assert not bpy.data.texts['Codex_Chat.txt'].as_string()
    assert s.chat_lines[0].body == 'No messages yet.'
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
    # Session IDs must arrive before completion and survive cancellation/save.
    fake.write_text("""#!/usr/bin/env python3
import json, time
print(json.dumps({'type': 'thread.started', 'thread_id': '22222222-2222-4222-8222-222222222222'}), flush=True)
time.sleep(30)
""")
    bpy.ops.codex.send()
    deadline = time.monotonic() + 10
    while addon._session_id != '22222222-2222-4222-8222-222222222222' and time.monotonic() < deadline:
        time.sleep(0.05)
        addon.tick()
    assert addon._job is not None
    assert addon._session_id == '22222222-2222-4222-8222-222222222222'
    addon.save_session()
    assert '22222222-2222-4222-8222-222222222222' in bpy.data.texts[addon._SESSION_TEXT].as_string()
    bpy.ops.codex.cancel()
    addon.restore_session()
    assert addon._session_id == '22222222-2222-4222-8222-222222222222'
    # Answer-only mode discards even invalid model code and blocks manual apply.
    fake.write_text("""#!/usr/bin/env python3
import json, sys, pathlib
assert 'read-only' in sys.argv
assert sys.argv[sys.argv.index('--disable')+1] == 'image_generation'
assert 'Current request mode: ANSWER' in sys.stdin.read()
print(json.dumps({'type': 'thread.started', 'thread_id': '22222222-2222-4222-8222-222222222222'}))
pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps({
    'message': 'Advice without scene changes', 'code': 'THIS IS NOT PYTHON'}))
""")
    s.task_mode = 'ANSWER'
    s.execution_mode = 'IMMEDIATE'
    before = set(bpy.data.objects.keys())
    assert bpy.ops.codex.send() == {'FINISHED'}
    deadline = time.monotonic() + 15
    while addon._job and time.monotonic() < deadline:
        time.sleep(0.05)
        addon.tick()
    assert addon._job is None
    assert 'Advice without scene changes' in bpy.data.texts['Codex_Response.txt'].as_string()
    assert not bpy.data.texts['Codex_Result.py'].as_string()
    assert set(bpy.data.objects.keys()) == before
    addon.text_block('Codex_Result.py', "bpy.ops.mesh.primitive_cube_add()")
    assert bpy.ops.codex.apply() == {'CANCELLED'}
    assert set(bpy.data.objects.keys()) == before
    # Files mode uses a persistent output workspace and can return scene code.
    fake.write_text("""#!/usr/bin/env python3
import json, sys, pathlib
assert 'workspace-write' in sys.argv
assert sys.argv[sys.argv.index('--enable')+1] == 'image_generation'
prompt = sys.stdin.read()
assert 'Current request mode: FILES' in prompt
assert 'actual image generation tool' in prompt
folder = pathlib.Path(sys.argv[sys.argv.index('-C')+1])
(folder / 'asset.txt').write_text('Persistent generated asset')
print(json.dumps({'type': 'thread.started', 'thread_id': '22222222-2222-4222-8222-222222222222'}))
pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps({
    'message': 'Asset created',
    'code': "bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = 'CodexFilesSmoke'"}))
""")
    s.task_mode = 'FILES'
    s.output_dir = str(Path(tmp) / 'assets')
    s.execution_mode = 'REVIEW'
    assert bpy.ops.codex.send() == {'FINISHED'}
    assert addon._job.task_mode == 'FILES'
    s.task_mode = 'PYTHON'
    s.output_dir = str(Path(tmp) / 'other-assets')
    deadline = time.monotonic() + 15
    while addon._job and time.monotonic() < deadline:
        time.sleep(0.05)
        addon.tick()
    assert addon._job is None
    assert (Path(tmp) / 'assets' / 'asset.txt').read_text() == 'Persistent generated asset'
    assert not (Path(tmp) / 'other-assets').exists()
    assert 'Asset created' in bpy.data.texts['Codex_Response.txt'].as_string()
    assert bpy.data.objects.get('CodexFilesSmoke') is None
    assert bpy.ops.codex.apply() == {'FINISHED'}
    assert bpy.data.objects.get('CodexFilesSmoke') is not None
addon.append_chat('Codex', 'A long response with wrapped lines. ' * 60)
assert len(s.chat_lines) > 10
assert all(len(line.body) <= addon._chat_width for line in s.chat_lines)
assert s.chat_line == len(s.chat_lines) - 1
addon._session_id = 'old-session'
addon.reset_conversation()
assert addon._session_id == ''
assert addon.reset_conversation in bpy.app.handlers.load_pre
addon.unregister()
assert addon.reset_conversation not in bpy.app.handlers.load_pre
with RestrictBlend():
    addon.register()
    addon.unregister()
print('CODEX_SMOKE_OK')
