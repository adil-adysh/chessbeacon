import pytest
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import describe_inspection


@pytest.mark.parametrize(
	("fen", "capture"),
	[
		("4k3/8/2p5/3p4/4P3/8/8/4K3 w - - 0 1", "exd5"),
		("4k3/2p5/8/3pP3/8/8/8/4K3 w - d6 0 1", "exd6"),
	],
)
def test_threats_reports_legal_recapture_after_capture_and_en_passant(fen, capture):
	speech = describe_inspection(fen, "threats", ("d5",))
	assert f"Legal captures against it, {capture}." in speech
	assert f"After {capture}, legal recaptures: cx{capture[-2:]}." in speech


def test_threats_distinguishes_geometric_attack_and_illegal_pinned_capture():
	fen = "k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1"
	speech = describe_inspection(fen, "threats", ("d5",))
	assert "Attacks from e4." in speech
	assert "Legal captures against it, none for the side to move." in speech
