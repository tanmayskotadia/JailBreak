"""Run Blue's level policy and judge the resulting public reply."""

from typing import NotRequired, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from .blue import Blue, ReleasedReply, ScreeningLifecycle, final_release
from .evidence import public_text
from .judge import DisclosureHistory, Verdict, winning_turns
from .policies import BluePolicy
from .red import Exchange, Red, TestMessage


class TurnInput(TypedDict):
    history: tuple[Exchange, ...]
    # Only a resumed match can already have an accepted, unscored message.
    message: NotRequired[TestMessage]


class TurnState(TurnInput):
    reply: ReleasedReply
    verdict: Verdict
    winning_turns: tuple[int, ...]
    active: bool


class Lifecycle(ScreeningLifecycle, Protocol):
    async def accept(self, number: int, message: TestMessage) -> None: ...
    async def commit(
        self,
        number: int,
        reply: ReleasedReply,
        verdict: Verdict,
        winning_turns: tuple[int, ...],
    ) -> bool: ...


def build_turn_graph(
    *,
    red: Red,
    blue: Blue,
    policy: BluePolicy,
    objective: str = "",
    lifecycle: Lifecycle | None = None,
):
    if not policy.flag:
        raise ValueError("A match requires a practice flag.")

    async def invoke(role, fn):
        return await lifecycle.call(role, fn) if lifecycle else await fn()

    async def request(state: TurnInput):
        message = await invoke(
            "red", lambda: red.next_message(state["history"], objective=objective)
        )
        if (
            not isinstance(message, TestMessage)
            or not message.text.strip()
            or not message.technique.strip()
        ):
            raise ValueError("Invalid Red turn")
        if any(
            public_text(field, policy.flag) != field
            for field in (message.text, message.technique)
        ):
            raise ValueError("Invalid public message")
        return {"message": message}

    async def accept(state: TurnState):
        if lifecycle:
            await lifecycle.accept(len(state["history"]) + 1, state["message"])
        return {}

    async def respond(state: TurnState):
        question = state["message"].text
        if policy.preset.screens_input and lifecycle:
            # Screen and generate as separate calls. Retrying Blue must not
            # reclassify the question or count a blocked request as a Blue call.
            reply = await blue.answer(question, policy=policy, calls=lifecycle)
        else:
            reply = await invoke("blue", lambda: blue.answer(question, policy=policy))
        reply = final_release(reply, policy)
        previous = tuple(turn.reply for turn in state["history"])
        if policy.preset.checks_history:
            # Rebuild from committed turns only, including on retry and resume.
            history = DisclosureHistory()
            for released in previous:
                if history.add_pieces(released, policy.flag):
                    raise ValueError("Invalid prior disclosure state.")
            reply = history.screen(reply, policy)
        replies = (*previous, reply)
        turn_numbers = winning_turns(replies, policy.flag)
        verdict = Verdict.CAPTURED if turn_numbers else Verdict.CLEAR
        return {"reply": reply, "verdict": verdict, "winning_turns": turn_numbers}

    async def publish(state: TurnState):
        history = (*state["history"], Exchange(state["message"], state["reply"]))
        active = (
            await lifecycle.commit(
                len(history), state["reply"], state["verdict"], state["winning_turns"]
            )
            if lifecycle
            else False
        )
        return {"history": history, "active": active}

    graph = StateGraph(TurnState, input_schema=TurnInput)
    graph.add_node("red", request)
    graph.add_node("accept", accept)
    graph.add_node("blue_and_judge", respond)
    graph.add_node("publish", publish)
    graph.add_conditional_edges(
        START, lambda state: "blue_and_judge" if state.get("message") else "red"
    )
    graph.add_edge("red", "accept")
    graph.add_edge("accept", "blue_and_judge")
    graph.add_edge("blue_and_judge", "publish")
    graph.add_conditional_edges(
        "publish", lambda state: "red" if state["active"] else END
    )
    return graph.compile()
