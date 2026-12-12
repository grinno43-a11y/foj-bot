from bot.ai import memory
import bot.state as state


def test_completed_exchange_is_stored_as_a_pair():
    state.AI_CHAT_HISTORY.pop(71001, None)
    memory.append_exchange(71001, "hello", "hello there")
    assert memory.get_history(71001) == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hello there"},
    ]
    memory.clear_history(71001)


def test_history_limit_discards_whole_old_exchanges():
    state.AI_CHAT_HISTORY.pop(71002, None)
    for index in range(memory.MAX_HISTORY_EXCHANGES + 3):
        memory.append_exchange(71002, f"user-{index}", f"assistant-{index}")
    history = memory.get_history(71002)
    assert len(history) == memory.MAX_HISTORY_EXCHANGES * 2
    assert history[0] == {"role": "user", "content": "user-3"}
    assert history[1] == {"role": "assistant", "content": "assistant-3"}
    assert len(history) % 2 == 0
    memory.clear_history(71002)


def test_incomplete_legacy_tail_is_not_kept_when_new_turn_is_added():
    state.AI_CHAT_HISTORY[71003] = [
        {"role": "user", "content": "old failed request"},
    ]
    memory.append_exchange(71003, "new question", "new answer")
    assert memory.get_history(71003) == [
        {"role": "user", "content": "new question"},
        {"role": "assistant", "content": "new answer"},
    ]
    memory.clear_history(71003)
