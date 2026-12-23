from tack_kit.log.canonical import answer_meaning, intent_meaning, text_meaning


def test_key_order_does_not_change_the_meaning() -> None:
    assert intent_meaning("save", {"a": 1, "b": {"c": 2, "d": 3}}) == intent_meaning(
        "save", {"b": {"d": 3, "c": 2}, "a": 1}
    )


def test_a_whole_number_means_the_same_however_it_is_written() -> None:
    # RFC 8785 writes 1.0 as 1 and -0 as 0.
    assert intent_meaning("save", {"n": [1.0, -0.0]}) == intent_meaning(
        "save", {"n": [1, 0]}
    )
    assert intent_meaning("save", {"n": 1.5}) != intent_meaning("save", {"n": 1})


def test_true_is_not_one() -> None:
    assert intent_meaning("save", {"n": True}) != intent_meaning("save", {"n": 1})
    assert intent_meaning("save", {"n": False}) != intent_meaning("save", {"n": 0})


def test_an_absent_args_means_an_empty_object() -> None:
    assert intent_meaning("save", None) == intent_meaning("save", {})
    assert answer_meaning("card1", "yes", None) == answer_meaning("card1", "yes", {})
    assert intent_meaning("save", None) != intent_meaning("save", {"a": None})


def test_text_is_compared_code_point_for_code_point() -> None:
    # Composed (NFC) and decomposed (NFD).
    assert text_meaning("caf\u00e9") != text_meaning("cafe\u0301")


def test_every_meaning_field_counts() -> None:
    assert intent_meaning("save", {}) != intent_meaning("send", {})
    assert answer_meaning("card1", "yes", {}) != answer_meaning("card2", "yes", {})
    assert answer_meaning("card1", "yes", {}) != answer_meaning("card1", "no", {})
    assert answer_meaning("card1", "yes", {"a": 1}) != answer_meaning(
        "card1", "yes", {"a": 2}
    )
