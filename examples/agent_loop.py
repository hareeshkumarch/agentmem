from __future__ import annotations

import argparse
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from agentmem import Memory, Run

Message = dict[str, str]
ModelCall = Callable[[str, list[Message]], str]

INSTRUCTIONS = (
    "You are a helpful assistant with long-term memory. The block below is what memory holds that may bear on "
    "the user's message. Use it when it helps, prefer the newest dated facts, and say so when memory has "
    "nothing on the question."
)


def system_prompt(memory_text: str) -> str:
    held = memory_text or "Nothing in memory matches this message yet."
    return f"{INSTRUCTIONS}\n\n<memory>\n{held}\n</memory>"


@dataclass
class Turn:
    reply: str
    memory_tokens: int
    memory_facts: int
    saved: str
    job_id: UUID | None = None


@dataclass
class MemoryAgent:
    run: Run
    model: ModelCall
    extract: bool
    token_budget: int = 800
    background: bool = False
    history: list[Message] = field(default_factory=list)

    def turn(self, message: str) -> Turn:
        block = self.run.context(message, token_budget=self.token_budget)
        self.history.append({"role": "user", "content": message})
        reply = self.model(system_prompt(block.text), list(self.history))
        self.history.append({"role": "assistant", "content": reply})
        if self.background:
            job = self.run.remember_later(message, kind="user_message", extract=self.extract)
            return Turn(reply, block.tokens, len(block.facts), "queued as a background job", job.id)
        written = self.run.remember(message, kind="user_message", extract=self.extract)
        if not self.extract:
            saved = "kept the message; no facts extracted (the server has no extraction model)"
        else:
            saved = f"{len(written.changes)} memory change(s)"
        return Turn(reply, block.tokens, len(block.facts), saved)


def anthropic_model(name: str, max_tokens: int) -> ModelCall:
    import anthropic
    from anthropic.types import AssistantMessageParam, MessageParam, UserMessageParam

    client = anthropic.Anthropic()

    def wire(item: Message) -> MessageParam:
        if item["role"] == "user":
            return UserMessageParam(role="user", content=item["content"])
        return AssistantMessageParam(role="assistant", content=item["content"])

    def call(system: str, messages: list[Message]) -> str:
        response = client.messages.create(
            model=name, max_tokens=max_tokens, system=system, messages=[wire(item) for item in messages]
        )
        return "".join(block.text for block in response.content if block.type == "text")

    return call


def show_prompt(system: str, messages: list[Message]) -> str:
    return (
        f"(no model set, so this is what one would receive)\n--- system ---\n{system}\n--- user ---\n"
        + (messages[-1]["content"])
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat with an agent that reads memory before every answer.")
    parser.add_argument("--url", default=os.environ.get("AGENTMEM_URL", "http://localhost:8000"))
    parser.add_argument("--key", default=os.environ.get("AGENTMEM_API_KEY"))
    parser.add_argument("--user", default=os.environ.get("AGENTMEM_USER", "me"))
    parser.add_argument("--agent", default="chat-agent")
    parser.add_argument("--model", help="Anthropic model name; leave out to print the prompt instead")
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--budget", type=int, default=800, help="tokens of memory to put in each prompt")
    parser.add_argument("--background", action="store_true", help="save each message as a background job")
    args = parser.parse_args(argv)
    if not args.key:
        print("set AGENTMEM_API_KEY or pass --key (agentmem-server create-project prints one)", file=sys.stderr)
        return 2
    model = anthropic_model(args.model, args.max_tokens) if args.model else show_prompt
    with Memory(args.url, api_key=args.key, user=args.user, agent=args.agent) as mem:
        extract = mem.project().extraction is not None
        with mem.run(f"chat-{uuid.uuid4().hex[:8]}") as run:
            agent = MemoryAgent(run, model, extract, args.budget, args.background)
            print(f"run {run.run_id}; type a message, or an empty line to stop")
            for line in sys.stdin:
                message = line.strip()
                if not message:
                    break
                turn = agent.turn(message)
                print(turn.reply)
                print(f"[memory: {turn.memory_facts} fact(s), {turn.memory_tokens} tokens; saved: {turn.saved}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
