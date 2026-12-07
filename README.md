# Codex for Blender

A lightweight Blender sidebar for Codex CLI. Prompt with scene context, inspect the generated Python, and apply it to your scene.

A bridge for using OpenAI Codex in Blender 3D. The add-on accesses the Codex CLI through Python's `subprocess` module and carries out Blender tasks using generated Python code. This approach lets you review and evaluate the generated code before execution.

A Blender sidebar with a prompt field, model selection, reasoning levels (low through ultra), and two execution modes. Codex runs in a separate CLI process while Blender stays responsive.

![Codex for Blender screenshot](screenshot.png)

## Setup

1. Install the Codex CLI and sign in using `codex login` in a terminal.
2. In Blender, open **Edit → Preferences → Add-ons → Install from Disk**, install `dist/codex_blender.zip`, and enable the add-on.
3. Open the 3D View sidebar with **N → Codex**.
4. Enter a prompt, select a model, reasoning level, and execution mode. Defaults are **Codex default**, **Low**, CLI path `codex`, and **Run immediately**.

Alternatively, open `load_in_blender.py` in Blender's Text Editor and run it. Adjust its project path if needed. Running it again reloads the add-on without restarting Blender.

## Execution modes

- **Review first**: click **Generate for review**, then **Review Python** and **Apply to scene**. Opening a text switches that editor to the Text Editor; use Blender's editor selector to return to the 3D View.
- **Run immediately** (default): click **Generate and run**. Generated Python is applied on Blender's main thread when the response arrives. No extra Apply click is required.

The selected execution mode is captured when sending the request. Changing it later does not change an in-flight request. Empty code, failed requests, and cancelled requests do not execute code. Responses and error details are stored in the `Codex_Response.txt` Blender text block, accessible through the Text Editor.

Generated Python runs with full Blender Python permissions. Save important scenes before applying code. Scene edits support Blender undo where available; file or external effects cannot be undone. Runtime errors can leave partial changes.

## Models and connection

**Codex default** uses your CLI's configured model. **Custom model ID** accepts another model ID. Available models and reasoning levels depend on your account, CLI and model. `ultra` is passed through unchanged; unsupported settings appear as CLI errors.

The add-on sends your prompt and a scene snapshot (Blender version, mode, active object, and names, types, positions and selection of up to 200 objects). It uses your existing CLI login and calls `codex exec` without a shell in a temporary directory with the read-only CLI sandbox. Generated code is executed separately inside Blender according to the selected execution mode. Follow-up requests resume the same Codex session by its explicit ID. Each request includes a fresh scene snapshot and execution feedback. Use **New conversation** to start over. Opening a Blender file or restarting/reloading the add-on also starts a new conversation. The session ID is held in memory, not saved in the `.blend` file. Codex stores conversation history in `$CODEX_HOME/sessions` (normally `~/.codex/sessions`); resetting the conversation does not delete those files. An autonomous feedback loop is not implemented. Requests time out after ten minutes.

## Validation

```sh
blender --background --factory-startup --python-exit-code 1 --python tests/smoke.py
```

Tests use a fake CLI process inside Blender 5.3 to check registration, reload, session capture and resume, conversation reset, execution feedback, review and immediate execution, captured execution mode, empty code, CLI errors, and cancellation. Live model calls and graphical layout are not covered. Declared minimum version: Blender 4.2 (not separately tested).

CLI documentation: https://developers.openai.com/codex/noninteractive/

Developed by Codex & bewegende Architektur e.U.

## License

Licensed under the [GNU General Public License, version 3 or later](LICENSE) (SPDX: `GPL-3.0-or-later`).
