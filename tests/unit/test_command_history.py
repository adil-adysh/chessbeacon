from globalPlugins.accessibleLichess.accessible_lichess.application.command_history import CommandHistory


def test_history_recall_restores_draft_without_executing_commands():
	history = CommandHistory()
	history.remember("line 1(4)")
	history.remember("value e4")
	assert history.recall("unfinished", previous=True) == "value e4"
	assert history.recall("value e4", previous=True) == "line 1(4)"
	assert history.recall("line 1(4)", previous=False) == "value e4"
	assert history.recall("value e4", previous=False) == "unfinished"
