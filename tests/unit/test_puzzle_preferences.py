from globalPlugins.accessibleLichess.accessible_lichess.application.puzzle_preferences import (
	PuzzleTrainingPreferencesStore,
)


def test_recent_training_filters_persist_with_bounded_deduplicated_recents() -> None:
	storage: dict[str, object] = {}
	store = PuzzleTrainingPreferencesStore(storage, recent_limit=2)
	store.record_selection("fork", "harder")
	store.record_selection("pin", "normal")
	preferences = store.record_selection("fork", "easier")

	assert preferences.theme == "fork"
	assert preferences.difficulty == "easier"
	assert preferences.recent_themes == ("fork", "pin")
	assert PuzzleTrainingPreferencesStore(storage).current() == preferences


def test_invalid_preference_values_fall_back_or_are_rejected() -> None:
	store = PuzzleTrainingPreferencesStore({
		"theme": "../secret",
		"difficulty": "impossible",
		"recentThemes": '["mix", "bad slug", "fork"]',
	})

	assert store.current().theme == "mix"
	assert store.current().difficulty == "normal"
	assert store.current().recent_themes == ("mix", "fork")
	assert store.current().auto_next is False
	try:
		store.record_selection("../secret", "normal")
	except ValueError as error:
		assert "theme" in str(error)
	else:
		raise AssertionError("invalid theme preference accepted")


def test_corrupt_or_oversized_recent_theme_data_is_ignored() -> None:
	for value in ("[" * 1200 + "0" + "]" * 1200, "x" * 4097, "not-json"):
		store = PuzzleTrainingPreferencesStore({"recentThemes": value})
		assert store.current().recent_themes == ()


def test_invalid_difficulty_type_is_rejected_as_value_error() -> None:
	store = PuzzleTrainingPreferencesStore({})
	try:
		store.record_selection("fork", [])  # type: ignore[arg-type]
	except ValueError as error:
		assert "difficulty" in str(error)
	else:
		raise AssertionError("invalid difficulty accepted")


def test_offline_database_location_is_persisted_and_validated() -> None:
	storage: dict[str, object] = {}
	store = PuzzleTrainingPreferencesStore(storage)
	store.set_offline_database_path("C:/puzzles/lichess.csv")
	assert store.offline_database_path == "C:/puzzles/lichess.csv"
	assert PuzzleTrainingPreferencesStore(storage).offline_database_path == "C:/puzzles/lichess.csv"
	for value in ("", "\0bad", "x" * 4097):
		try:
			store.set_offline_database_path(value)
		except ValueError:
			pass
		else:
			raise AssertionError("invalid offline database path accepted")


def test_auto_next_preference_defaults_off_and_survives_filter_changes() -> None:
	storage: dict[str, object] = {}
	store = PuzzleTrainingPreferencesStore(storage)
	assert store.current().auto_next is False
	store.set_auto_next(True)
	store.record_selection("fork", "harder")
	assert PuzzleTrainingPreferencesStore(storage).current().auto_next is True
	store.set_auto_next(False)
	assert store.current().auto_next is False
	try:
		store.set_auto_next(1)  # type: ignore[arg-type]
	except TypeError:
		pass
	else:
		raise AssertionError("non-boolean auto-next preference accepted")
