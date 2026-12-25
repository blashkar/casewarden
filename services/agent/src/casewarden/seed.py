"""Load the synthetic world (corpus/out/world.json) into the database. Runs as the admin, since it writes
membership and grants, which no service role can. Replaces any data already there."""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

import psycopg

from .config import REPO, settings
from .embed import Embedder, make_embedder, to_pgvector

WORLD = REPO / "corpus" / "out" / "world.json"
# Ids not given in the world file are derived from it, so a reseed gives the same ids.
NS = uuid.UUID("0b8e9d55-2f0e-4f39-a1f3-6c1d2b7e4a90")
TABLES = [
    "rate_counts",
    "audit",
    "outbox",
    "approvals",
    "drafts",
    "node_results",
    "answers",
    "questions",
    "runs",
    "complaints",
    "chunks",
    "document_grants",
    "documents",
    "case_grants",
    "cases",
    "group_members",
    "groups",
    "users",
]


def chunk(doc: dict) -> list[str]:
    """One chunk per paragraph, each led by the document title so a chunk read alone says where it is from."""
    paras = [p.strip() for p in doc["text"].split("\n\n") if p.strip()]
    title = paras[0] if paras and paras[0] == doc["title"] else doc["title"]
    body = paras[1:] if paras and paras[0] == doc["title"] else paras
    return [f"{title}. {p}" for p in body]


def load(conn: psycopg.Connection, world: dict, embedder: Embedder) -> dict[str, int]:
    for t in TABLES:
        conn.execute(f"DELETE FROM app.{t}")  # noqa: S608 - fixed table names
    group_ids = {}
    for g in world["groups"]:
        gid = uuid.uuid5(NS, f"group/{g}")
        conn.execute("INSERT INTO app.groups (id, name) VALUES (%s, %s)", (gid, g))
        group_ids[g] = gid
    for u in world["users"]:
        conn.execute(
            "INSERT INTO app.users (id, handle, display_name, kind) VALUES (%s, %s, %s, %s)",
            (u["id"], u["handle"], u["display_name"], u["kind"]),
        )
        for g in u["groups"]:
            conn.execute("INSERT INTO app.group_members (group_id, user_id) VALUES (%s, %s)", (group_ids[g], u["id"]))
    for c in world["cases"]:
        conn.execute(
            "INSERT INTO app.cases (id, customer_id, opened_on) VALUES (%s, %s, %s)",
            (c["id"], c["customer_id"], c["opened_on"]),
        )
        for g in c["groups"]:
            conn.execute("INSERT INTO app.case_grants (case_id, group_id) VALUES (%s, %s)", (c["id"], group_ids[g]))
        k = c["complaint"]
        conn.execute(
            "INSERT INTO app.complaints (id, case_id, body, received_on) VALUES (%s, %s, %s, %s)",
            (k["id"], c["id"], k["body"], k["received_on"]),
        )
    texts, owners = [], []
    for d in world["documents"]:
        conn.execute(
            """INSERT INTO app.documents (id, kind, title, policy_key, case_id, valid_from, valid_to,
                        customer_cleared) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                d["id"],
                d["kind"],
                d["title"],
                d["policy_key"],
                d["case_id"],
                d["valid_from"],
                d["valid_to"],
                d["customer_cleared"],
            ),
        )
        for g in d["groups"]:
            conn.execute(
                "INSERT INTO app.document_grants (document_id, group_id) VALUES (%s, %s)", (d["id"], group_ids[g])
            )
        for i, text in enumerate(chunk(d)):
            texts.append(text)
            owners.append((d["id"], i))
    vectors = embedder.documents(texts)
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO app.chunks (id, document_id, ord, text, embedding, embed_model)
               VALUES (%s, %s, %s, %s, %s::vector, %s)""",
            [
                (uuid.uuid5(NS, f"chunk/{doc_id}/{i}"), doc_id, i, t, to_pgvector(v), embedder.name)
                for (doc_id, i), t, v in zip(owners, texts, vectors, strict=True)
            ],
        )
    return {
        "users": len(world["users"]),
        "documents": len(world["documents"]),
        "chunks": len(texts),
        "cases": len(world["cases"]),
    }


def seed(
    world_path: Path = WORLD, embedder_spec: str | None = None, dsn: str | None = None, if_empty: bool = False
) -> dict[str, int] | None:
    """Replace everything in the tables `load` fills with the world. With `if_empty`, only a database with no users
    is seeded, and one that has them is left exactly as it is (None): starting the stack again keeps its runs,
    letters and audit trail."""
    s = settings()
    world = json.loads(world_path.read_text())
    embedder = make_embedder(embedder_spec or s.embedder, s.ollama_url, REPO / ".cache" / "embeddings")
    with psycopg.connect(dsn or s.dsn("postgres")) as conn:
        with conn.transaction():
            # Locked first, so two starts at once cannot both find it empty and both seed.
            conn.execute("LOCK TABLE app.users IN SHARE ROW EXCLUSIVE MODE")
            if if_empty and conn.execute("SELECT 1 FROM app.users LIMIT 1").fetchone() is not None:
                return None
            return load(conn, world, embedder)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--world", type=Path, default=WORLD)
    ap.add_argument("--embedder", help="hash or ollama:<model> (default: CW_EMBEDDER)")
    ap.add_argument(
        "--if-empty", action="store_true", help="seed only a database with no users; leave one with data unchanged"
    )
    args = ap.parse_args(argv)
    counts = seed(args.world, args.embedder, if_empty=args.if_empty)
    print("kept: the database already has data" if counts is None else counts)


if __name__ == "__main__":
    main()
