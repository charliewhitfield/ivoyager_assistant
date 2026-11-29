# assistant.gd
# This file is part of I, Voyager
# https://ivoyager.dev
# *****************************************************************************
# Copyright 2019-2026 Charlie Whitfield
# I, Voyager is a registered trademark of Charlie Whitfield in the US
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# *****************************************************************************
extends Node

## Singleton [IVAssistant] is the user's assistant: an AI of the user's choosing
## that operates the app for them.
##
## It reaches the app in process, through the same declarations and dispatch a
## test client's requests use ([IVAssistantDispatcher]), so it runs in any
## build, release and web included. It sees only the user's surface: the
## members classes mark as the user's, widgets and input actions
## (SPECIFICATION.md §11.1). A model is given [member instructions] and a tool
## set ([method get_tool_set]), which the project names, through the user's
## connection ([member connections]), which the setup wizard makes; the user
## talks with it in [member conversation], which a chat box
## ([IVAssistantChatBox]) shows. Inert unless the project enables it in
## [code]ivoyager_assistant.cfg[/code] under [code][assistant][/code]. See
## SPECIFICATION.md §12.

## Emitted when [member show_api_commands] changes.
signal show_api_commands_changed(is_shown: bool)

const ERR_NOT_ALLOWED := 5
## The user's setting for [member show_api_commands], in an I, Voyager Core
## project's IVSettingsManager.
const API_COMMANDS_SETTING := &"show_api_commands"
## The tool a connection test asks the model to call, beside its tool set's.
const TEST_TOOL := {
	"name": "confirm_connection",
	"description": "Confirms that the app can reach you. Call it when the app asks.",
	"parameters": {"type": "object", "properties": {
		"greeting": {"type": "string",
				"description": "One short sentence greeting the person you will help."},
	}, "required": ["greeting"]},
}
const TEST_REQUEST := ("This is a test of your connection to the app, sent by the app itself."
		+ " Call the tool confirm_connection with a short greeting for the person you will"
		+ " be helping. Call no other tool.")

## The assistant's display name: [code]assistant_name[/code] in the config,
## else the project's name.
var assistant_name := ""
## The model's instructions, the assistant's personality: the project's
## [code]instructions_file[/code], with [code]{assistant_name}[/code] filled in.
var instructions := ""
## The providers the project offers and the user's connection; null while
## disabled.
var connections: IVAssistantConnections
## The user's conversation with the assistant; null while disabled.
var conversation: IVAssistantConversation
## Whether a chat box shows the tools the assistant calls: the project's
## [code]show_api_commands[/code], or with [code]show_api_commands_setting[/code]
## in an I, Voyager Core project, the user's setting [constant API_COMMANDS_SETTING],
## which the project may show as an option. Read only.
var show_api_commands := false

var _dispatcher: IVAssistantDispatcher # null while disabled
var _settings_manager: Node # IVSettingsManager, while it holds the user's setting
var _tool_set_entries: Dictionary[String, Array] = {}
var _feedback_url := ""
var _setup_wizard: IVAssistantSetupWizard


func _ready() -> void:
	var config := IVAssistantPluginUtils.get_ivoyager_config(
			"res://addons/ivoyager_assistant/ivoyager_assistant.cfg")
	var configured_name: String = config.get_value("assistant", "assistant_name", "")
	var project_name: String = ProjectSettings.get_setting("application/config/name", "")
	assistant_name = configured_name if configured_name else project_name
	var enabled: bool = config.get_value("assistant", "enabled", false)
	if !enabled:
		return
	var translations: Array = config.get_value("assistant", "translations", [])
	for path: String in translations:
		var translation: Translation = load(path)
		TranslationServer.add_translation(translation)
	_dispatcher = IVAssistantDispatcher.new(get_tree(), true)
	var instructions_file: String = config.get_value("assistant", "instructions_file", "")
	if instructions_file:
		var text := FileAccess.get_file_as_string(instructions_file)
		if !text:
			push_error("IVAssistant: can't read instructions_file '%s'" % instructions_file)
		instructions = text.format({"assistant_name": assistant_name})
	_feedback_url = config.get_value("assistant", "feedback_url", "")
	if config.has_section("assistant_tool_sets"):
		for tool_set_name in config.get_section_keys("assistant_tool_sets"):
			var entries: Array = config.get_value("assistant_tool_sets", tool_set_name)
			_tool_set_entries[tool_set_name] = entries
	connections = IVAssistantConnections.new(config)
	conversation = IVAssistantConversation.new(connections, instructions, get_tool_set,
			assistant_name)
	show_api_commands = config.get_value("assistant", "show_api_commands", false)
	if config.get_value("assistant", "show_api_commands_setting", true):
		_add_api_commands_setting.call_deferred()


## Whether the project enables the assistant.
func is_enabled() -> bool:
	return _dispatcher != null


## The names of the tool sets the project offers, under
## [code][assistant_tool_sets][/code] in the config.
func get_tool_set_names() -> Array[String]:
	var names: Array[String] = []
	names.assign(_tool_set_entries.keys())
	return names


## Returns tool set [param tool_set_name] built from what exists now, or null
## if the project offers no such set or the assistant isn't enabled. Build it
## once the simulator has started; an entry the app lacks is left out and
## listed in [member IVAssistantToolSet.omitted].
func get_tool_set(tool_set_name: String) -> IVAssistantToolSet:
	if !_dispatcher or !_tool_set_entries.has(tool_set_name):
		return null
	var tool_set := IVAssistantToolSet.new(tool_set_name, _tool_set_entries[tool_set_name],
			_dispatcher.automation, request)
	_dispatcher.release()
	return tool_set


## Whether the user may choose their connection: the assistant is enabled and
## the project presets none.
func has_setup_wizard() -> bool:
	return _dispatcher != null and !connections.preset_provider


## Opens the setup wizard, where the user connects a model, if
## [method has_setup_wizard].
func open_setup_wizard() -> void:
	if !has_setup_wizard():
		return
	if !_setup_wizard:
		_setup_wizard = IVAssistantSetupWizard.new(connections, test_connection, assistant_name,
				get_tool_set_names(), _feedback_url)
		get_tree().root.add_child(_setup_wizard)
	_setup_wizard.open()


## Confirms [param connection] with one request: the model is given the
## instructions and its tool set, and asked to call [constant TEST_TOOL].
## Returns [code]{"ok": bool, "message": String}[/code], the message for the
## user, in their language. Build tool sets only once the simulator has started.
func test_connection(connection: IVAssistantConnection) -> Dictionary:
	var tool_set := get_tool_set(connection.tool_set_name)
	if !tool_set:
		return {"ok": false, "message": tr(&"TXT_ASSISTANT_NO_TOOL_SET_CONSTRUCTOR")
				% connection.tool_set_name}
	var definitions := tool_set.definitions.duplicate()
	definitions.append(TEST_TOOL)
	var messages: Array[Dictionary] = [connection.make_user_message(TEST_REQUEST)]
	var reply := await connection.send(instructions, definitions, messages)
	if !reply:
		return {"ok": false, "message": connection.error}
	var tool_calls: Array[Dictionary] = reply.tool_calls
	for tool_call in tool_calls:
		if tool_call.name != TEST_TOOL.name:
			continue
		var arguments: Dictionary = tool_call.arguments
		var greeting := str(arguments.get("greeting", "")).strip_edges()
		if !greeting:
			return {"ok": true, "message": tr(&"TXT_ASSISTANT_TEST_CONNECTED")}
		return {"ok": true, "message": tr(&"TXT_ASSISTANT_TEST_GREETING_CONSTRUCTOR")
				% [assistant_name, greeting]}
	if tool_calls:
		var tool_name: String = tool_calls[0].name
		return {"ok": true, "message": tr(&"TXT_ASSISTANT_TEST_WRONG_TOOL_CONSTRUCTOR") % tool_name}
	var text: String = reply.text
	match reply.stop:
		"refusal":
			return {"ok": false, "message": tr(&"TXT_ASSISTANT_TEST_DECLINED")}
		"length":
			return {"ok": false, "message": tr(&"TXT_ASSISTANT_TEST_CUT_OFF")}
	return {"ok": false, "message": tr(&"TXT_ASSISTANT_TEST_NO_TOOL_CONSTRUCTOR")
			% text.strip_edges().left(300)}


## Answers [param method] in process, as the TCP server answers a client's
## request but on the user's surface alone: [code]describe[/code],
## [code]get[/code], [code]call[/code], the widgets or the input actions, with
## [param params] as JSON would give them (SPECIFICATION.md §4). Returns the
## result, or a Dictionary
## [code]{"_error": {"code": ..., "message": ...}}[/code] (§3.3). Call it on
## the main thread.
func request(method: String, params := {}) -> Variant:
	if !_dispatcher:
		return {"_error": {"code": ERR_NOT_ALLOWED, "message": "The assistant is not enabled"}}
	var result: Variant = _dispatcher.dispatch(method, params)
	_dispatcher.release()
	return result


# The plugin names no Core class, so it finds IVSettingsManager by its autoload
# name, which may come after this one. Core reads the settings cache, and a
# project's preinitializer asks has_setting(), only after its init_delay frames,
# so a default set at the end of the first frame is in time.
func _add_api_commands_setting() -> void:
	_settings_manager = get_node_or_null(^"/root/IVSettingsManager")
	if !_settings_manager:
		return
	_settings_manager.call(&"set_default", API_COMMANDS_SETTING, show_api_commands)
	_settings_manager.connect(&"initialized", _read_api_commands_setting)
	_settings_manager.connect(&"changed", _on_setting_changed)


func _read_api_commands_setting() -> void:
	var is_shown: bool = _settings_manager.call(&"get_setting", API_COMMANDS_SETTING)
	if is_shown == show_api_commands:
		return
	show_api_commands = is_shown
	show_api_commands_changed.emit(is_shown)


func _on_setting_changed(setting: StringName, _value: Variant) -> void:
	if setting == API_COMMANDS_SETTING:
		_read_api_commands_setting()
