# ivoyager_assistant

Provides interface for AI operation of an app to facilitate 1) tests during AI-assisted development and 2) an in-app AI chat assistant that can drive the app, e.g., as an accessibility feature.

A Godot Editor plugin, part of the [I, Voyager](https://ivoyager.dev) ecosystem. Both uses go through one interface: what the project's classes declare. The plugin knows Godot, not the project, so it needs no other plugin, and a change in a project needs no change here. Examples in the docs come from I, Voyager's [Core plugin](https://github.com/ivoyager/ivoyager_core).

## Installation

Add the plugin as a git submodule at `addons/ivoyager_assistant` and enable it in Project Settings → Plugins. It registers two autoloads: `IVAssistantServer` (the test client's TCP server) and `IVAssistant` (the user's assistant, off by default).

Settings are in `ivoyager_assistant.cfg`. Override any of them in your project's `res://ivoyager_override.cfg`.

## Declaring what a client may use

A class declares what a client may read and call. Nothing in it refers to the plugin:

```gdscript
const AUTOMATION_METHODS: Array[StringName] = [&"set_time"]
const AUTOMATION_USER_METHODS: Array[StringName] = [&"set_time_from_date_clock_elements"]
const AUTOMATION_USER_PROPERTIES: Array[StringName] = [&"time"]

func is_automation_available(member: StringName) -> bool:
	match member:
		&"set_time", &"set_time_from_date_clock_elements":
			return IVCoreSettings.allow_time_setting
	return true
```

Members in the `USER` lists are also open to the user's assistant; the rest are for test clients only. The plugin finds declaring objects among autoloads, named roles and the scene tree, and reads each member's `##` doc comment as its description. Widgets are listed and operated the way a user operates them, named by their accessibility properties. See SPECIFICATION.md §10–11.

## AI-driven testing

In a debug build, the server listens for newline-delimited JSON-RPC on `127.0.0.1:29071`:

- `describe` — every declared object, member, argument, enum and visible widget
- `get` / `call` — read declared properties, call declared methods
- `list_widgets` / `operate_widget` — drive the GUI as a user does
- `screenshot`, `press_action`, `warp_mouse`, `project_to_screen`, `find_nodes`, `read_node_text`, ...
- A JSON array is a batch, run within one frame.

```
{"id": 1, "method": "call", "params": {"object": "SelectionManager", "method": "select_by_name", "args": {"name": "PLANET_MARS"}}}
```

`tools/` holds a shell client (`assistant_client.sh`), a Python client and Godot launcher for a project's own test scripts (`assistant_client.py`), and `godot_executable.py`, which picks the Godot build for a project. Core's [test runners](https://github.com/ivoyager/ivoyager_core/tree/master/tools) are working examples. To run several instances at once, give each its own port: `-- --assistant-port=<port>`.

## The user's assistant

A user talks with an AI of their choosing, which operates the app through the same declarations. It works in any build, release and web included. The model is never part of the plugin: the user connects one in a setup wizard, either a local server (Ollama, LM Studio, llama.cpp) or a service with their own key (Anthropic, OpenAI, Gemini, Groq, OpenRouter, Poe, ...).

To offer it:

- in your override config, set `[assistant] enabled=true` and give `instructions_file`, the assistant's personality
- name tool sets under `[assistant_tool_sets]`: a short list for a small model, `describe`/`get`/`call` for a large one
- place an `IVAssistantChatBox` in your GUI, and a button that calls `IVAssistant.open_setup_wizard()`
- optionally, offer `IVAssistant.show_api_commands` (show the tools the assistant calls) as a user setting

The plugin's text is translated into English and German. The [I, Voyager Planetarium](https://github.com/ivoyager/planetarium)'s assistant, Galileo, is a working example: see its [`ivoyager_override.cfg`](https://github.com/ivoyager/planetarium/blob/master/ivoyager_override.cfg) and [`preinitializer.gd`](https://github.com/ivoyager/planetarium/blob/master/planetarium/preinitializer.gd).

Still to come: MCP, speech, and a model shipped with an app.

## Security

The TCP server binds to localhost, runs only in debug builds unless configured otherwise, and has no authentication. Clients reach only declared members. The user's assistant reaches only the members marked as the user's, and never the chat box or the setup wizard. A key the user asks to remember is stored unencrypted under `user://` and sent only to its provider.

## Documentation

- SPECIFICATION.md — the protocol, every method, configuration and the test tools
- CODING_PLAN.md — what is done and what is planned
- CHANGELOG.md — changes by release

The plugin is developed using Claude Code.

## License

Apache License 2.0. See LICENSE.txt.
