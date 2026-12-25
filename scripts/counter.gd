class_name Counter
extends RefCounted
## Placeholder game logic, here so the first test has something to check.

var value: int = 0


func add(amount: int) -> void:
	value += amount


func reset() -> void:
	value = 0
