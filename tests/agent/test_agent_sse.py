from drop.agent.sse import SseEvent, iter_sse


def test_iter_sse():
    lines = [": ping", "", "id: 7", "event: delivery.created", 'data: {"seq": 7}', "", "data: a", "data: b", ""]
    assert list(iter_sse(lines)) == [SseEvent("ping", "", None), SseEvent("delivery.created", '{"seq": 7}', "7"),
                                     SseEvent("message", "a\nb", None)]


def test_an_event_without_data_or_unfinished_at_the_end_is_not_dispatched():
    lines = ["event: delivery.created", "", "data:x", "data:", "", "event: delivery.failed", "data: {}"]
    assert list(iter_sse(lines)) == [SseEvent("message", "x\n", None)]


def test_one_space_after_the_colon_is_dropped_and_line_endings_are_ignored():
    lines = ["event:delivery.created\r\n", "data:  two\n", "retry: 10", "\r\n"]
    assert list(iter_sse(lines)) == [SseEvent("delivery.created", " two", None)]
