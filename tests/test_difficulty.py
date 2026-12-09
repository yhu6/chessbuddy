import pytest

from backend.difficulty import level_config, level_label, level_limits, level_options


def test_low_levels_use_skill():
    cfg = level_config(1)
    assert cfg["kind"] == "skill" and cfg["skill"] == 0 and cfg["depth"] == 2
    cfg3 = level_config(3)
    assert cfg3["kind"] == "skill" and cfg3["skill"] == 5


def test_mid_levels_use_elo_with_clamping():
    cfg = level_config(5)
    assert cfg["kind"] == "elo" and cfg["elo"] == 1530
    # clamp to a narrower probed range
    cfg = level_config(4, elo_min=1500, elo_max=2000)
    assert cfg["elo"] == 1500
    cfg = level_config(9, elo_min=1350, elo_max=1600)
    assert cfg["elo"] == 1600


def test_level_10_is_full_strength():
    cfg = level_config(10)
    assert cfg["kind"] == "full"
    opts = level_options(10)
    assert opts["UCI_LimitStrength"] is False
    assert opts["Skill Level"] == 20


def test_options_mapping():
    opts = level_options(2)
    assert opts["Skill Level"] == 2
    assert "UCI_Elo" not in opts
    opts = level_options(7)
    assert opts["UCI_LimitStrength"] is True
    assert opts["UCI_Elo"] == 1890


def test_limits():
    lim = level_limits(1)
    assert lim.time == 0.15 and lim.depth == 2
    lim = level_limits(10)
    assert lim.time == 1.5 and lim.depth == 20


def test_invalid_level():
    for bad in (0, 11, "3", None):
        with pytest.raises((ValueError, TypeError)):
            level_config(bad)


def test_labels():
    assert level_label(1) == "beginner"
    assert level_label(10) == "maximum"
    assert "Elo" in level_label(6)
