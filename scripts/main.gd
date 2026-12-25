extends Node2D

var counter := Counter.new()


func _ready() -> void:
	counter.add(1)
	$Label.text = "Placeholder: %d" % counter.value
