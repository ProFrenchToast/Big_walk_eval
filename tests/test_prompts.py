from big_walk_eval.dataset import PUZZLES_DIR, load_puzzles
from big_walk_eval.prompts import (
    BIG_WALK_CONTROLS,
    BIG_WALK_GOURD,
    system_prompt,
    with_look_around,
    with_turn_tool,
)


def _prompt(**kwargs) -> str:
    return system_prompt(
        name="Ash",
        others=["Birch"],
        game_name="Big Walk",
        controls=BIG_WALK_CONTROLS,
        max_game_ms=10_000,
        max_tool_calls=10,
        **kwargs,
    )


def test_reward_description_only_when_given():
    assert BIG_WALK_GOURD in _prompt(reward_description=BIG_WALK_GOURD)
    assert "vice" not in _prompt()


def test_prompt_asks_for_introductions_not_search():
    p = _prompt()
    assert "introduce yourselves" in p
    assert "find the other players" not in p


def test_start_line_depends_on_the_spawns():
    assert "You start facing the other players" in _prompt(start_facing=True)
    p = _prompt(start_facing=False)
    assert "You start facing" not in p
    assert "introduce yourselves" in p


def test_only_facing_spawns_count_as_facing():
    candidates = {p.id: p for p in load_puzzles(PUZZLES_DIR / "candidates")}
    assert candidates["teller_window"].starts_facing(2)
    for name in ("invisible_ink", "poet_and_priest", "tall_button", "semaphore_rooms"):
        assert not candidates[name].starts_facing(2), name


def test_controls_explain_arms_and_carrying_players():
    controls = with_turn_tool(with_look_around(BIG_WALK_CONTROLS))
    for text in ("another player", "Show what you carry", "- Point:", "- Raise an arm:"):
        assert text in controls


def test_prompt_says_when_others_see_a_raised_arm():
    assert "only if the hold is the last action of your turn" in BIG_WALK_CONTROLS
