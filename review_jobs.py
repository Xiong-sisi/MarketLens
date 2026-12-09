"""Queue and execute daily evidence reviews."""
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from time import time
from uuid import uuid4

from redis import Redis
from rq import Queue, Retry, SimpleWorker, Worker, get_current_job
from rq.job import Job
from rq.serializers import JSONSerializer

from documents import DEFAULT_DB, search_documents

QUEUE = "stock-watch-reviews"
HISTORY = "stock-watch:review-history"
RETENTION = 7 * 24 * 3600


@lru_cache(maxsize=2)
def connection(for_worker=False):
    return Redis.from_url(
        os.getenv("STOCK_WATCH_REDIS_URL", "redis://127.0.0.1:6379/0"),
        socket_connect_timeout=2, socket_timeout=None if for_worker else 2,
    )


def queue(redis):
    return Queue(QUEUE, connection=redis, serializer=JSONSerializer)


def enqueue(data):
    topic = data.get("topic")
    if not isinstance(topic, str) or not 1 <= len(topic.strip()) <= 60:
        raise ValueError("请输入 1 到 60 个字符的题材关键词")
    terms = {term for term in re.split(r"[\s、，；,;]+", topic.lower()) if term}
    if not 1 <= len(terms) <= 12:
        raise ValueError("请输入 1 到 12 个不同的关键词")
    try:
        since = date.fromisoformat(data["since"])
        until = date.fromisoformat(data["until"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("请选择有效的起止日期") from exc
    total = (until - since).days + 1
    if not 1 <= total <= 31 or until == date.max:
        raise ValueError("一次可复盘 1 到 31 天，结束日期需不早于开始日期")
    topic = topic.strip()
    job_id = "review-" + uuid4().hex
    redis = connection()
    with redis.pipeline() as pipe:
        queue(redis).enqueue_call(
            run_review, args=(topic, since.isoformat(), until.isoformat()),
            job_id=job_id, timeout=120, ttl=RETENTION, result_ttl=RETENTION,
            failure_ttl=RETENTION, retry=Retry(max=1), pipeline=pipe,
            meta={"topic": topic, "since": since.isoformat(), "until": until.isoformat(),
                  "completed": 0, "total": total},
        )
        pipe.zadd(HISTORY, {job_id: time()})
        pipe.zremrangebyrank(HISTORY, 0, -101)
        pipe.execute()
    return job_id


def run_review(topic, since, until):
    job = get_current_job()
    job.meta["completed"] = 0
    job.save_meta()
    first = date.fromisoformat(since)
    days = (date.fromisoformat(until) - first).days + 1
    result = []
    with closing(sqlite3.connect(DEFAULT_DB.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        for index in range(days):
            day = (first + timedelta(days=index)).isoformat()
            matches = search_documents(db, query=topic, since=day, until=day, limit=3)
            result.append({"date": day, "documents": matches})
            job.meta["completed"] = index + 1
            job.save_meta()
    return result


def serialize_job(job):
    return {
        "id": job.id, **job.meta, "status": job.get_status(refresh=False).value,
        "created_at": job.created_at.replace(tzinfo=timezone.utc).isoformat(),
    }


def list_jobs():
    redis = connection()
    ids = redis.zrevrange(HISTORY, 0, 99)
    jobs = Job.fetch_many([value.decode() for value in ids], connection=redis, serializer=JSONSerializer)
    return [serialize_job(job) for job in jobs if job is not None]


def get_job(job_id):
    redis = connection()
    if redis.zscore(HISTORY, job_id) is None:
        return None
    (job,) = Job.fetch_many([job_id], connection=redis, serializer=JSONSerializer)
    if job is None:
        return None
    result = serialize_job(job)
    if result["status"] == "finished":
        result["days"] = job.return_value()
    return result


if __name__ == "__main__":
    redis = connection(for_worker=True)
    worker_class = SimpleWorker if os.name == "nt" else Worker
    worker = worker_class([queue(redis)], connection=redis, serializer=JSONSerializer)
    worker.work(burst="--burst" in sys.argv)
