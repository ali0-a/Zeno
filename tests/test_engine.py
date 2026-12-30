import asyncio

import pytest
from helpers import FakeDesktop, ScriptProvider, call, finished, until

from zeno.config import Settings
from zeno.engine import Engine
from zeno.schemas import Action, TaskRequest


def engine(tmp_path, *messages, **settings):
    return Engine(Settings(data_dir=tmp_path, **settings), FakeDesktop(), ScriptProvider(*messages))


async def test_review_requires_approval_before_actual_input(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 100, "y": 120}), finished())
    job = await subject.start(TaskRequest(prompt="Click the button", mode="review"))
    await until(lambda: job.pending is not None)
    assert not subject.desktop.actions
    subject.decide(job, "approve")
    await subject.runner
    assert len(subject.desktop.actions) == 1
    assert job.status == "completed"


async def test_denial_never_delivers_the_action(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 100, "y": 120}), finished("Declined."))
    job = await subject.start(TaskRequest(prompt="Click the button", mode="review"))
    await until(lambda: job.pending is not None)
    subject.decide(job, "deny")
    await subject.runner
    assert not subject.desktop.actions
    assert "denied" in [event["kind"] for event in job.events]


async def test_autonomy_sends_input_and_redacts_typed_text_in_journal(tmp_path):
    subject = engine(tmp_path, call({"action": "type", "text": "private-typed-value"}), finished())
    job = await subject.start(TaskRequest(prompt="Enter the value", mode="autonomous"))
    await subject.runner
    assert subject.desktop.actions[0].text == "private-typed-value"
    assert job.status == "completed"
    assert "private-typed-value" not in subject.journal.read_text()


async def test_invalid_coordinates_never_reach_desktop(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 640, "y": 20}))
    job = await subject.start(TaskRequest(prompt="Click", mode="autonomous"))
    await subject.runner
    assert job.status == "failed"
    assert not subject.desktop.actions


async def test_stop_interrupts_inference_without_delivering_input(tmp_path):
    class SlowProvider(ScriptProvider):
        async def complete(self, messages):
            await asyncio.sleep(60)
            return call({"action": "click", "x": 10, "y": 10})

    subject = Engine(Settings(data_dir=tmp_path), FakeDesktop(), SlowProvider())
    job = await subject.start(TaskRequest(prompt="Wait", mode="autonomous"))
    await asyncio.sleep(0.01)
    subject.stop(job)
    await asyncio.wait_for(subject.runner, 1)
    assert job.status == "stopped"
    assert not subject.desktop.actions


async def test_stop_unblocks_pending_approval(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 10, "y": 10}))
    job = await subject.start(TaskRequest(prompt="Click", mode="review"))
    await until(lambda: job.pending is not None)
    subject.stop(job)
    await subject.runner
    assert job.status == "stopped"
    assert not subject.desktop.actions


async def test_takeover_discards_action_planned_against_old_screen(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()

    class DelayedProvider(ScriptProvider):
        async def complete(self, messages):
            if not self.requests:
                self.requests.append(messages.copy())
                started.set()
                await release.wait()
                return call({"action": "click", "x": 10, "y": 10})
            return finished("Replanned after takeover.")

    subject = Engine(Settings(data_dir=tmp_path), FakeDesktop(), DelayedProvider())
    job = await subject.start(TaskRequest(prompt="Click", mode="autonomous"))
    await started.wait()
    subject.pause(job)
    await subject.manual(Action(action="type", text="manual input"))
    release.set()
    subject.resume(job)
    await subject.runner
    assert [a.action for a in subject.desktop.actions] == ["type"]
    assert job.status == "completed"


async def test_manual_input_blocked_while_agent_active(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 10, "y": 10}))
    job = await subject.start(TaskRequest(prompt="Click", mode="review"))
    with pytest.raises(ValueError, match="Pause"):
        await subject.manual(Action(action="click", x=20, y=20))
    subject.stop(job)
    await subject.runner


async def test_second_task_cannot_race_active_task(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 10, "y": 10}))
    job = await subject.start(TaskRequest(prompt="First"))
    with pytest.raises(ValueError, match="already active"):
        await subject.start(TaskRequest(prompt="Second"))
    subject.stop(job)
    await subject.runner


async def test_time_limit_applies_while_waiting_for_approval(tmp_path):
    subject = engine(tmp_path, call({"action": "click", "x": 10, "y": 10}), max_seconds=0.05)
    job = await subject.start(TaskRequest(prompt="Click", mode="review"))
    await subject.runner
    assert job.status == "limit_reached"
    assert not subject.desktop.actions


async def test_duplicate_tool_ids_rejected_before_input(tmp_path):
    message = call({"action": "click", "x": 10, "y": 10})
    message["tool_calls"] *= 2
    subject = engine(tmp_path, message)
    job = await subject.start(TaskRequest(prompt="Click", mode="autonomous"))
    await subject.runner
    assert job.status == "failed"
    assert not subject.desktop.actions


async def test_haiku_batch_executes_only_first_action_and_acknowledges_all_ids(tmp_path):
    first = call({"action": "click", "x": 10, "y": 10})
    second = call({"action": "type", "text": "must-not-be-typed"})["tool_calls"][0]
    second["id"] = "call-2"
    first["tool_calls"].append(second)
    subject = engine(tmp_path, first, finished())
    await subject.start(TaskRequest(prompt="Click", mode="autonomous"))
    await subject.runner
    assert [action.action for action in subject.desktop.actions] == ["click"]
    acknowledged = [item for item in subject.provider.requests[1] if item.get("role") == "tool"]
    assert [item["tool_call_id"] for item in acknowledged] == ["call-1", "call-2"]
    assert "Not executed" in acknowledged[1]["content"]


async def test_reviewer_sees_actual_text_but_finished_journal_does_not(tmp_path):
    subject = engine(tmp_path, call({"action": "type", "text": "review-this-value"}), finished())
    job = await subject.start(TaskRequest(prompt="Enter the value", mode="review"))
    await until(lambda: job.pending is not None)
    assert job.pending["action"]["text"] == "review-this-value"
    assert "review-this-value" not in str(job.events)
    subject.decide(job, "approve")
    await subject.runner
    assert "review-this-value" not in subject.journal.read_text()


async def test_stop_awaits_admitted_input_and_never_sends_next_action(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()

    class InProgressDesktop(FakeDesktop):
        async def _execute(self, action):
            started.set()
            await release.wait()
            self.actions.append(action)

    desktop = InProgressDesktop()
    provider = ScriptProvider(
        call({"action": "click", "x": 10, "y": 10}), call({"action": "type", "text": "must-not-run"})
    )
    subject = Engine(Settings(data_dir=tmp_path), desktop, provider)
    job = await subject.start(TaskRequest(prompt="Work", mode="autonomous"))
    await started.wait()
    subject.stop(job)
    await asyncio.sleep(0)
    assert not subject.runner.done()
    release.set()
    await subject.runner
    assert [action.action for action in desktop.actions] == ["click"]
    assert job.status == "stopped"


async def test_default_mode_handles_all_routine_inputs_automatically(tmp_path):
    subject = engine(
        tmp_path,
        call({"action": "click", "x": 10, "y": 12}),
        call({"action": "type", "text": "hello"}),
        finished("Done"),
    )
    job = await subject.start(TaskRequest(prompt="Complete the form"))
    await subject.runner
    assert job.mode == "autonomous" and job.status == "completed"
    assert [action.action for action in subject.desktop.actions] == ["click", "type"]
    assert not any(event["kind"] == "approval" for event in job.events)


@pytest.mark.parametrize(
    ("kind", "question", "answer"),
    [
        ("approval", "Send the draft to the project team?", "approve"),
        ("question", "Which folder should I use?", "The project folder."),
    ],
)
async def test_default_task_waits_for_the_specific_request(tmp_path, kind, question, answer):
    subject = engine(
        tmp_path,
        call({"action": "click", "x": 10, "y": 12}),
        call({"kind": kind, "question": question}, "ask_user"),
        finished("Done"),
    )
    job = await subject.start(TaskRequest(prompt="Help me prepare the project update"))
    await until(lambda: job.status == "awaiting_approval")
    assert [action.action for action in subject.desktop.actions] == ["click"]
    assert job.pending == {"kind": kind, "question": question, "action": None}
    assert not subject.runner.done()
    subject.decide(job, answer)
    await subject.runner
    assert job.replies == [{"question": question, "answer": answer, "kind": kind}]
    assert job.status == "completed"


async def test_continue_autonomously_releases_only_routine_review_actions(tmp_path):
    subject = engine(
        tmp_path,
        call({"action": "click", "x": 10, "y": 12}),
        call({"action": "click", "x": 20, "y": 30}),
        call({"question": "Which account should I use?"}, "ask_user"),
        finished("Done"),
    )
    job = await subject.start(TaskRequest(prompt="Work", mode="review"))
    await until(lambda: job.pending is not None)
    assert job.pending["kind"] == "action"
    subject.enable_autonomy(job)
    await until(lambda: job.pending is not None and job.pending["kind"] == "approval")
    assert [action.action for action in subject.desktop.actions] == ["click", "click"]
    subject.enable_autonomy(job)
    assert not job.decision.is_set()
    subject.decide(job, "Use the work account.")
    await subject.runner
    assert job.status == "completed" and job.mode == "autonomous"
