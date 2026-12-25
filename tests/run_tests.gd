extends SceneTree
## Minimal headless test runner.
## Usage: godot --headless -s tests/run_tests.gd
## Runs every tests/test_*.gd, calls each method named test_*, and exits
## with code 1 if any test fails or no tests are found.


func _initialize() -> void:
	var passed := 0
	var failed := 0
	var dir := DirAccess.open("res://tests")
	if dir == null:
		printerr("cannot open res://tests")
		quit(1)
		return
	var files := Array(dir.get_files())
	files.sort()
	for file in files:
		if not (file.begins_with("test_") and file.ends_with(".gd")):
			continue
		var script = load("res://tests/" + file)
		if script == null or not script.can_instantiate():
			printerr("FAIL %s: script did not load" % file)
			failed += 1
			continue
		var instance = script.new()
		for method in script.get_script_method_list():
			var method_name: String = method["name"]
			if not method_name.begins_with("test_"):
				continue
			var result = instance.call(method_name)
			if result is String and result == "":
				passed += 1
				print("pass %s.%s" % [file, method_name])
			else:
				failed += 1
				printerr("FAIL %s.%s: %s" % [file, method_name, str(result)])
	print("%d passed, %d failed" % [passed, failed])
	quit(1 if failed > 0 or passed == 0 else 0)
