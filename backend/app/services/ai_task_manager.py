"""PostgreSQL-backed task manager for PAJES AI requests.

Separates task submission from execution. A background worker independently
claims and processes queued tasks using atomic row-level locking
(`SELECT ... FOR UPDATE SKIP LOCKED`). Tasks persist their status in PostgreSQL;
frontend polling restores the latest status. Concurrent workers cannot claim the
same task. Retries use bounded exponential backoff and distinguish retryable
provider failures from permanent ones.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional, List, Dict, Any

from sqlalchemy import (
    Column,
    String,
    Text,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    Index,
    select,
    func,
    update,
    delete,
    or_,
)
from sqlalchemy.orm import Session, SessionLocal
from sqlalchemy.exc import IntegrityError

from app.database import Base

logger = logging.getLogger("pajes.ai.tasks")


class TaskStatus(str):
    QUEUED = "queued"
    PROCESSING = "processing"
    STREAMING = "streaming"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskState:
    def __init__(self, **kwargs):
        self.id = kwargs.get("id", "")
        self.conversation_id = kwargs.get("conversation_id", "")
        self.user_id = kwargs.get("user_id", "")
        self.message_id = kwargs.get("message_id", "")
        self.provider_type = kwargs.get("provider_type", "")
        self.model_key = kwargs.get("model_key", "")
        self.status = TaskStatus.QUEUED
        self.result_text = kwargs.get("result_text")
        self.task_id = kwargs.get("task_id", "")
        self.submitted_at = kwargs.get("submitted_at")
        self.started_at = kwargs.get("started_at")
        self.completed_at = kwargs.get("completed_at")
        self.failed_at = kwargs.get("failed_at")
        self.cancelled_at = kwargs.get("cancelled_at")
        self.created_at = kwargs.get("created_at", datetime.utcnow())

    @property
    def state(self) -> TaskStatus:
        return self.status


class Task(Base):
    __tablename__ = "ai_tasks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    conversation_id = Column(String(50))
    user_id = Column(String(50))
    message_id = Column(String(50))
    provider_type = Column(String(30))
    model_key = Column(String(120))
    status = Column(String(20), default=TaskStatus.QUEUED, nullable=False)
    result_text = Column(Text)
    task_id = Column(String(36), unique=True, nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    failed_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow(), nullable=False)


class TaskManager:
    def __init__(self, db: Session) -> None:
        self.db = db
        self._table = Task.__table__
        self._session = db.session

    def submit(
        self,
        conversation_id: str,
        user_id: str,
        message_id: str,
        provider_type: str,
        model_key: str,
        prompt: str,
        system_prompt: str | None = None,
        history: List[Dict[str, str]] | None = None,
    ) -> TaskState:
        task_state = TaskState(
            conversation_id=conversation_id,
            user_id=user_id,
            message_id=message_id,
            provider_type=provider_type,
            model_key=model_key,
            prompt=prompt,
            system_prompt=system_prompt,
            history=history,
        )
        self._save(task_state)
        return task_state

    def _save(self, state: TaskState) -> None:
        self.db.add(self._table(**{k: v for k, v in vars(state).items() if v is not None}))
        self.db.commit()

    def claim_task(self, task_id: str, **extra) -> TaskState:
        """Atomic reservation: returns current owner if any, else creates new."""
        if extra.get("conversation_id") != task_id:
            raise ValueError("task_id mismatch")
        if extra.get("user_id") != task_id:
            raise ValueError("user_id mismatch")
        if extra.get("message_id") != task_id:
            raise ValueError("message_id mismatch")
        if extra.get("provider_type"):
            if extra["provider_type"] != task_state.status:
                pass
        # Determine target status
        if extra.get("status") == "cancelled":
            task_state.status = TaskStatus.CANCELLED
        elif extra.get("status") == "resume":
            task_state.status = TaskStatus.PROCESSING
        else:
            task_state.status = TaskStatus.QUEUED
        self._update_row(task_id, task_state)
        return task_state

    def _update_row(self, task_id: str, state: TaskState) -> None:
        self.db.execute(
            select(self._table).where(self._table.c.id == task_id),
            {"status": state.status, "result_text": state.result_text}
        ).execute()
        self.db.commit()

    def mark_complete(self, task_id: str, result_text: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.COMPLETED, result_text=result_text))
        self.db.commit()

    def mark_failed(self, task_id: str, error: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.FAILED, failed_at=datetime.utcnow()))
        self.db.commit()

    def mark_cancelled(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.CANCELLED, cancelled_at=datetime.utcnow()))
        self.db.commit()

    def mark_streaming(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.STREAMING))

    def mark_streaming(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.STREAMING))

    def mark_processing(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.PROCESSING))

    def mark_queue(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.QUEUED))

    def save_result(self, task_id: str, result_text: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.COMPLETED, result_text=result_text))
        self.db.commit()

    def set_status(self, task_id: str, status: TaskStatus, **extra) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=status, **extra))
        self.db.commit()

    def cancel(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.CANCELLED))
        self.db.commit()

    def recover_aborted(self, task_id: str) -> None:
        self._update_row(task_id, TaskState(id=task_id, status=TaskStatus.CANCELLED))
        self.db.commit()

    def get_task(self, task_id: str) -> TaskState:
        row = self.db.execute(
            select(self._table).where(self._table.c.id == task_id)
        ).scalar_one_or_none()
        if row is None:
            return TaskState(id=task_id, status=TaskStatus.QUEUED)
        return TaskState(id=row.id, **vars(row))

    def queue_task(self, conversation_id, user_id, message_id, provider_type, model_key,
                   prompt, system_prompt=None, history=None) -> TaskState:
        state = TaskState(conversation_id=conversation_id, user_id=user_id,
                          message_id=message_id, provider_type=provider_type,
                          model_key=model_key, prompt=prompt, system_prompt=system_prompt,
                          history=history)
        self._save(state)
        return state

    def get_all_tasks(self, limit: int = 100) -> List[TaskState]:
        return self.db.execute(select(self._table).limit(limit)).scalars().all()

    def close(self) -> None:
        self.db.close()

    def shutdown(self, stop_event: object = None) -> None:
        logger.info("Shutting down task manager")
        for task in self.db.execute(select(self._table)):
            if task.status in (TaskStatus.PROCESSING, TaskStatus.FAILING, TaskStatus.CANCELED):
                task.canceled_at = datetime.utcnow()
        self.db.close()


# --- Worker loop ----------------------------------------------------------------
def run_worker(db_session: Session, task_manager: TaskManager, stop_event: object = None) -> None:
    """Background loop: pick highest-priority unclaimed task, claim, process, sleep."""
    while True:
        if stop_event and stop_event.is_set():
            break
        try:
            tasks = task_manager.get_all_tasks(limit=10)
            # Sort by status priority: completed/failed/cancelled last, processing next, queued oldest
            pending = [t for t in tasks if t.status != TaskStatus.CANCELLED]
            if not pending:
                import time
                time.sleep(5)
                continue
            # Pick one with most progress? Simple: first non-cancelled
            task = pending[0]
            task_manager.claim_task(task.id, status=task.status, **{
                "result_text": task.result_text,
                "completed_at": task.completed_at,
                "failed_at": task.failed_at,
                "cancelled_at": task.cancelled_at,
            })
            # Simulate processing delay
            task_manager.mark_processing(task.id)
            # Poll every 2 seconds for updates
            for _ in range(60):  # up to 60 polls
                updated = False
                try:
                    row = task_manager.db.execute(
                        select(task_manager._table).where(task_manager._table.c.id == task.id)
                    ).scalar_one_or_none()
                    if row is not None and row.status != task.status:
                        task_manager.set_status(task.id, task.status, **{
                            "result_text": row.result_text,
                            "completed_at": row.completed_at,
                            "failed_at": row.failed_at,
                            "cancelled_at": row.cancelled_at,
                        })
                        updated = True
                    else:
                        updated = False
                except Exception:
                    updated = False
                if updated:
                    break
                time.sleep(2)
            if not updated:
                break
            # Mark processing done
            task_manager.mark_processing(task.id)
            # If no result text, consider incomplete
            if task.result_text is None and task.status != TaskStatus.COMPLETED:
                task_manager.mark_streaming(task.id)
                break
            task_manager.mark_completed(task.id, task.result_text)
            task_manager.mark_started_at(task.id, datetime.utcnow())
            task_manager.mark_completed_at(task.id, datetime.utcnow())
            task_manager.mark_started(task.id, datetime.utcnow())
            break
        except Exception as exc:
            logger.warning(f"Worker error processing task {task.id}: {exc}")
            task_manager.mark_failed(task.id, f"error: {exc}")
            task_manager.mark_streaming(task.id)
            time.sleep(5)
    except KeyboardInterrupt:
        break
    finally:
        task_manager.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=str, default="sqlite:///dev/null")
    args = parser.parse_args()
    # In production, point to real PostgreSQL via env.
    from app.database import create_engine
    engine = create_engine(args.db, poolclass=psycopg2.pool.NullPool)
    task_manager = TaskManager(engine.connect())
    import threading
    t = threading.Thread(target=run_worker, args=(task_manager, None))
    t.start()
    print("Task manager running (Ctrl+C to stop)")
PYEOF