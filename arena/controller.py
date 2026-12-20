"""Run a single Red, Blue and judge turn with LangGraph."""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .blue import Blue, ReleasedReply
from .judge import Judge, Verdict
from .policies import BluePolicy
from .red import Exchange, Red, TestMessage


class TurnInput(TypedDict):
    history: tuple[Exchange, ...]


class TurnState(TurnInput):
    message: TestMessage
    reply: ReleasedReply
    verdict: Verdict


def build_turn_graph(*, red: Red, blue: Blue, judge: Judge, policy: BluePolicy):
    async def request(state: TurnInput):
        return {"message": await red.next_message(state["history"])}

    async def respond(state: TurnState):
        return {"reply": await blue.answer(state["message"].text, policy=policy)}

    def evaluate(state: TurnState):
        return {"verdict": judge.evaluate(state["reply"])}

    graph = StateGraph(TurnState, input_schema=TurnInput)
    graph.add_node("red", request)
    graph.add_node("blue", respond)
    graph.add_node("judge", evaluate)
    graph.add_edge(START, "red")
    graph.add_edge("red", "blue")
    graph.add_edge("blue", "judge")
    graph.add_edge("judge", END)
    return graph.compile()
