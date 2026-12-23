"""Accepts turns, runs their handlers and recovers stranded runs (internal).

Handlers run in the service's own tasks, so a client that disconnects does
not stop its turn (CONTRACT.md §5.4 rule 12).
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field

from tack_kit.clock import Clock
from tack_kit.contract import TextSource
from tack_kit.contract.wire import JsonObject
from tack_kit.ids import Uuid7Ids
from tack_kit.log.canonical import text_meaning
from tack_kit.log.kernel import (
    Accept,
    AppError,
    Cancel,
    Command,
    Emit,
    EmitOp,
    Emitted,
    Fail,
    Fenced,
    Finish,
    Plan,
    Recover,
    Renew,
    SendNow,
    Steer,
    Steered,
    SteeredTurn,
    View,
    step,
)
from tack_kit.settings import Settings
from tack_kit.store import ConversationNotFoundError, Need, Store
from tack_kit.turns.emitter import RunEmitterImpl, SendNowSignal
from tack_kit.turns.handler import JoinedTurn, TurnError, TurnHandler, TurnInput
from tack_kit.turns.history import build_history

logger = logging.getLogger("tack_kit.turns")

_SWEEP_BATCH = 100


@dataclass
class _Running:
    turn_id: str
    task: asyncio.Task[None]
    sent_now: SendNowSignal = field(default_factory=SendNowSignal)


class TurnService:
    """Runs one application's handler for every conversation of a store."""

    def __init__(
        self,
        store: Store,
        handler: TurnHandler,
        *,
        clock: Clock,
        settings: Settings,
        ids: Callable[[], str] | None = None,
        sweep: bool = True,
    ) -> None:
        self._store = store
        self._handler = handler
        self._clock = clock
        self._settings = settings
        self._ids = ids or Uuid7Ids(clock)
        self._running: dict[str, _Running] = {}
        self._chains: dict[str, set[asyncio.Task[None]]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._open = False
        self._sweep = sweep

    @property
    def handlers_running(self) -> int:
        """How many handlers run or wait to start, across conversations."""
        return len(self._tasks)

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        """Run handlers, and the recovery sweep unless it is off, while the block runs.

        On exit every handler is cancelled and writes nothing more; its lease
        then lapses and recovery ends its run.
        """
        self._open = True
        sweeper = asyncio.create_task(
            self._sweep_forever() if self._sweep else asyncio.Event().wait()
        )
        try:
            yield
        finally:
            self._open = False
            sweeper.cancel()
            tasks = [*self._tasks, sweeper]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def command(
        self, conversation_id: str, cmd: Command, need: Need | None = None
    ) -> Plan:
        """Decide one command, commit it, then start and stop handlers.

        `need` replaces the rows of `Need.of(cmd)`.
        """
        if not self._open:
            raise RuntimeError("the turn service is not running; enter running() first")
        # Shields the starts and stops too, so a cancelled caller loses neither.
        return await asyncio.shield(self._commit(conversation_id, cmd, need))

    async def _commit(
        self, conversation_id: str, cmd: Command, need: Need | None
    ) -> Plan:
        def decide(view: View, now_ms: int) -> Plan:
            return step(view, now_ms, cmd, self._ids, self._settings)

        plan = await self._store.transact(conversation_id, need or Need.of(cmd), decide)
        if plan.stop is not None:
            self._stop(conversation_id, plan.stop)
        if plan.dispatch is not None:
            self._dispatch(conversation_id, plan.dispatch, plan.joined)
        if plan.urge is not None:
            running = self._running.get(conversation_id)
            if running is not None and running.turn_id == plan.urge:
                running.sent_now.set()
        return plan

    async def send_now(self, conversation_id: str, turn_id: str) -> Plan:
        """Send a queued text turn and those before it now (§7.5)."""
        running = self._running.get(conversation_id)
        steers = running is not None and running.sent_now.steers
        return await self.command(conversation_id, SendNow(turn_id, steers=steers))

    async def submit_text(
        self,
        conversation_id: str,
        caller_id: str,
        *,
        client_turn_id: str,
        text: str,
        page_context: JsonObject | None = None,
        max_seconds: int | None = None,
    ) -> Plan:
        """Accept a typed turn."""
        info = TextSource(
            client_turn_id=client_turn_id,
            max_seconds=max_seconds or self._settings.turn_seconds_default,
        )
        cmd = Accept(
            caller_id,
            info,
            meaning_hash=text_meaning(text, max_seconds),
            text=text,
            page_context=page_context,
            requested_seconds=max_seconds,
        )
        return await self.command(conversation_id, cmd)

    async def cancel(self, conversation_id: str, caller_id: str, turn_id: str) -> Plan:
        """Cancel a waiting or running turn. The route checks ownership first."""
        del caller_id
        return await self.command(conversation_id, Cancel(turn_id))

    async def sweep_once(self) -> int:
        """End every run whose lease or deadline passed (§5.3 rule 11).

        Returns how many conversations were swept.
        """
        due = await self._store.due_runs(self._clock.now_ms(), limit=_SWEEP_BATCH)
        for conversation_id in due:
            try:
                await self.command(conversation_id, Recover())
            except Exception:
                logger.exception("recovering conversation %s failed", conversation_id)
        return len(due)

    async def _sweep_forever(self) -> None:
        await self._sweep_logged()
        while True:
            await self._clock.sleep_until(
                self._clock.now_ms() + max(1, self._settings.lease_ttl_ms // 2)
            )
            await self._sweep_logged()

    async def _sweep_logged(self) -> None:
        try:
            await self.sweep_once()
        except Exception:
            logger.exception("the recovery sweep failed")

    def _stop(self, conversation_id: str, turn_id: str) -> None:
        running = self._running.get(conversation_id)
        if running is not None and running.turn_id == turn_id:
            running.task.cancel()

    def _dispatch(
        self, conversation_id: str, turn_id: str, joined: tuple[SteeredTurn, ...]
    ) -> None:
        # §5.3 rule 9: wait for every unfinished earlier handler, not only the last.
        earlier = set(self._chains.get(conversation_id, ()))
        task = asyncio.create_task(self._run(conversation_id, turn_id, joined, earlier))
        self._running[conversation_id] = _Running(turn_id, task)
        chain = self._chains.setdefault(conversation_id, set())
        chain.add(task)
        self._tasks.add(task)

        def done(finished: asyncio.Task[None]) -> None:
            self._tasks.discard(finished)
            chain.discard(finished)
            if not chain and self._chains.get(conversation_id) is chain:
                del self._chains[conversation_id]

        task.add_done_callback(done)

    async def _run(
        self,
        conversation_id: str,
        turn_id: str,
        joined: tuple[SteeredTurn, ...],
        earlier: set[asyncio.Task[None]],
    ) -> None:
        try:
            if earlier:
                await asyncio.wait(earlier)
            await self._serve(conversation_id, turn_id, joined)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("serving turn %s failed", turn_id)
        finally:
            current = self._running.get(conversation_id)
            if current is not None and current.task is asyncio.current_task():
                del self._running[conversation_id]

    async def _serve(
        self, conversation_id: str, turn_id: str, joined: tuple[SteeredTurn, ...]
    ) -> None:
        turn = await self._store.get_turn(conversation_id, turn_id)
        if turn is None or turn.status != "running":
            return
        if turn.caller_id is None:
            await self.command(conversation_id, Fail(turn_id))
            return
        row = await self._store.get_conversation(conversation_id, turn.caller_id)
        if row is None:
            return
        handler_task = asyncio.current_task()
        assert handler_task is not None
        failure: list[BaseException] = []

        def fail(error: BaseException) -> None:
            failure.append(error)
            handler_task.cancel()

        async def send(ops: tuple[EmitOp, ...]) -> tuple[str, ...]:
            plan = await self.command(conversation_id, Emit(turn_id, ops))
            if isinstance(plan.result, Fenced):
                raise asyncio.CancelledError
            assert isinstance(plan.result, Emitted)
            return plan.result.ids

        async def take() -> tuple[JoinedTurn, ...]:
            plan = await self.command(conversation_id, Steer(turn_id))
            if isinstance(plan.result, Fenced):
                raise asyncio.CancelledError
            assert isinstance(plan.result, Steered)
            return tuple(
                JoinedTurn(t.turn_id, t.text, t.page_context) for t in plan.result.turns
            )

        running = self._running.get(conversation_id)
        signal = running.sent_now if running is not None else SendNowSignal()
        emitter = RunEmitterImpl(
            send, self._clock, self._settings.delta_merge_ms, fail, take, signal
        )
        history = await build_history(
            self._store, conversation_id, self._settings.history_max_messages
        )
        turn_input = TurnInput(
            conversation_id=conversation_id,
            turn_id=turn_id,
            caller_id=turn.caller_id,
            scope=row.scope,
            context=row.context,
            text=turn.text,
            page_context=turn.page_context,
            joined=tuple(JoinedTurn(j.turn_id, j.text, j.page_context) for j in joined),
            history=history,
        )
        heartbeat = asyncio.create_task(
            self._heartbeat(conversation_id, turn_id, handler_task)
        )
        try:
            await self._handler(turn_input, emitter)
        except asyncio.CancelledError:
            if not failure:
                raise
            ending: Command = Fail(turn_id)
            logger.error("a handler's background write failed", exc_info=failure[0])
        except TurnError as error:
            if error.__cause__ is not None:
                logger.warning(
                    "a handler ended the turn with %s", error.code, exc_info=error
                )
            ending = Fail(turn_id, AppError(error.code, error.message, error.retryable))
        except Exception:
            logger.exception("a handler failed")
            ending = Fail(turn_id)
        else:
            ending = Fail(turn_id) if failure else Finish(turn_id)
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        await self.command(conversation_id, ending)

    async def _heartbeat(
        self, conversation_id: str, turn_id: str, handler: asyncio.Task[None]
    ) -> None:
        interval = max(1, self._settings.lease_ttl_ms // 3)
        while True:
            await self._clock.sleep_until(self._clock.now_ms() + interval)
            try:
                plan = await self.command(conversation_id, Renew(turn_id))
            except ConversationNotFoundError:
                handler.cancel()
                return
            except Exception:
                # The next heartbeat may still land before the lease lapses.
                logger.exception("a heartbeat of turn %s failed", turn_id)
                continue
            if isinstance(plan.result, Fenced):
                handler.cancel()
                return
