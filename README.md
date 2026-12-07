# Codex for Blender

A lightweight Blender sidebar for Codex CLI. Prompt with scene context, inspect the generated Python, and apply it to your scene.

A bridge for using OpenAI Codex in Blender 3D. The add-on accesses the Codex CLI through Python's `subprocess` module and carries out Blender tasks using generated Python code. This approach lets you review and evaluate the generated code before execution.

A Blender sidebar with a prompt field, model selection, reasoning levels (low through ultra), three task modes, and two execution modes. Codex runs in a separate CLI process while Blender stays responsive.

![Codex for Blender screenshot](screenshot.png)

## Setup

1. Install the Codex CLI and sign in using `codex login` in a terminal.
2. In Blender, open **Edit → Preferences → Add-ons → Install from Disk**, install `dist/codex_blender.zip`, and enable the add-on.
3. Open the 3D View sidebar with **N → Codex**.
4. Select a task mode, model, reasoning level, and execution mode, then enter a prompt. Confirming an edited prompt with **Enter** sends it; leaving the edited field also confirms and sends it. You can also use the Generate button. Defaults are **2 · Blender Python**, **Codex default**, **Low**, CLI path `codex`, and **Run immediately**.

Alternatively, open `load_in_blender.py` in Blender's Text Editor and run it. Adjust its project path if needed. Running it again reloads the add-on without restarting Blender.

## Task modes

- **1 · Answer only**: ask questions without applying scene changes. Returned execution code is discarded, manual Apply is blocked, and the CLI uses the read-only sandbox with image generation disabled. Python examples can still appear in the explanation.
- **2 · Blender Python** (default): return Python for execution inside Blender. The CLI uses the read-only sandbox with image generation disabled and is instructed not to create asset files itself.
- **3 · Python + files**: additionally allow tools to generate images and other assets. The CLI uses the workspace-write sandbox with the output folder as its working directory and image generation enabled. Generated assets remain after the request finishes. Codex is instructed to report their paths, use real image generation for requested AI images, and pack image textures into the Blender file when applying them. If image generation is unavailable, it should explain that instead of substituting a procedural drawing.

The output folder defaults to `//codex_assets/`, beside the saved `.blend` file. For an unsaved file, save it first or choose an absolute output folder. Generated assets are available on disk even in **Review first** mode: review controls applying Python to Blender, not asset creation by the CLI. Task mode and output folder are captured when sending each request. Internal replies retain the same JSON structure in all modes.

## Execution modes

- **Review first**: click **Generate for review**, then **Review Python** and **Apply to scene**. Opening a text switches that editor to the Text Editor; use Blender's editor selector to return to the 3D View.
- **Run immediately** (default): click **Generate and run**. Generated Python is applied on Blender's main thread when the response arrives. No extra Apply click is required.

The selected execution mode is captured when sending the request. Changing it later does not change an in-flight request. Empty code, failed requests, and cancelled requests do not execute code. Prompts, replies, and errors appear directly in the sidebar chat, with ten visible lines, wrapped text, and a scrollbar for longer conversations. New messages scroll to the end. The displayed transcript is saved as `Codex_Chat.txt` in the Blender file. If an old transcript has no session ID, sending a new request archives it as `Codex_Chat_Previous.txt` rather than mixing it into a new conversation; **New conversation** clears it. Existing files from older versions show their latest stored response when available; earlier messages cannot be reconstructed by this view. The latest response and error details remain available in the `Codex_Response.txt` Blender text block through the Text Editor.

Generated Python runs with full Blender Python permissions. Save important scenes before applying code. Scene edits support Blender undo where available; file or external effects cannot be undone. Runtime errors can leave partial changes.

## Models and connection

**Codex default** uses your CLI's configured model. **Custom model ID** accepts another model ID. Available models and reasoning levels depend on your account, CLI and model. `ultra` is passed through unchanged; unsupported settings appear as CLI errors.

The add-on sends your prompt and a scene snapshot (Blender version, mode, active object, and names, types, positions and selection of up to 200 objects). It uses your existing CLI login and calls `codex exec` without a shell. Answer and Python tasks use a temporary working directory and the read-only CLI sandbox; file tasks use the persistent output folder and the workspace-write sandbox. Response/schema transport files remain temporary in all modes. Generated code is executed separately inside Blender according to the selected execution mode. Follow-up requests resume the same Codex session by its explicit ID. Each request includes a fresh scene snapshot and execution feedback. Session IDs are captured as soon as the CLI announces them, including during requests that are later cancelled. The header shows **New session** or **Active session**. The **New conversation** button appears only once a session ID is available; use it to start over. The session ID, execution feedback, and displayed chat are stored in the `.blend` file and restored when reopening it or reloading the add-on. Save the Blender file after chatting to keep the latest state. New files start without a session. The saved ID refers to the local Codex session; copying the `.blend` file to another computer does not copy that underlying session. Codex stores conversation history in `$CODEX_HOME/sessions` (normally `~/.codex/sessions`); resetting the conversation does not delete those files. An autonomous feedback loop is not implemented. Requests time out after ten minutes.

## Validation

```sh
blender --background --factory-startup --python-exit-code 1 --python tests/smoke.py
```

Tests use a fake CLI process inside Blender 5.3 to check registration and disabling under Blender’s restricted activation context, deferred initialization, reload, early session capture and resume, save/reopen in a fresh Blender process, add-on reload, file switching, chat persistence and wrapping, conversation reset, execution feedback, review and immediate execution, captured execution mode, empty code, CLI errors, cancellation, answer-only execution blocking, captured task modes, and persistent file output. Live model calls and graphical layout are not covered. Declared minimum version: Blender 4.2 (not separately tested).

CLI documentation: https://developers.openai.com/codex/noninteractive/

Developed by Codex & bewegende Architektur e.U.

## License

Licensed under the [GNU General Public License, version 3 or later](LICENSE) (SPDX: `GPL-3.0-or-later`).
