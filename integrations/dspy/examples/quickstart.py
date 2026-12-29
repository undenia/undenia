# SPDX-License-Identifier: Apache-2.0
"""A DSPy agent whose model calls and tool calls are recorded by Undenia.

pip install dspy-undenia
export OPENAI_API_KEY=...
export UNDENIA_ENDPOINT=https://gateway.example.com   # or the local sensor
export UNDENIA_TOKEN=...                              # gateway only
python quickstart.py
"""

import dspy

import dspy_undenia


def opening_hours(query: str) -> str:
    """Opening hours of our office in a city."""
    return f"{query}: 9:00 to 17:00"


class TravelDesk(dspy.Module):  # the class of the outermost module is the agent
    def __init__(self) -> None:
        super().__init__()
        self.react = dspy.ReAct("question -> answer", tools=[opening_hours], max_iters=3)

    def forward(self, question: str) -> dspy.Prediction:
        return self.react(question=question)


def main() -> None:
    dspy_undenia.enable()
    dspy.configure(lm=dspy.LM("openai/gpt-5-mini", temperature=1.0, max_tokens=20_000))
    print(TravelDesk()(question="When does the Lyon office open?").answer)
    dspy_undenia.disable()  # send what is still queued before the process ends


if __name__ == "__main__":
    main()
