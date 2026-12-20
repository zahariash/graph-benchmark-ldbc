import argparse
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import polars as pl
import relate
from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[1]
CSV_ROOT = REPO_ROOT / "csv"
DYNAMIC_ROOT = CSV_ROOT / "dynamic"
STATIC_ROOT = CSV_ROOT / "static"

RELATE_DB_PATH = Path(os.environ.get("RELATE_DB_PATH", Path(__file__).resolve().parent / "ldbc_snb_sf1.relate"))

JsonBlob = dict[str, Any]


@dataclass(frozen=True)
class EdgeSpec:
    path: Path
    src_label: str
    rel_type: str
    dst_label: str


NODE_FILES: dict[str, Path] = {
    "Comment": DYNAMIC_ROOT / "comment_0_0.csv",
    "Forum": DYNAMIC_ROOT / "forum_0_0.csv",
    "Person": DYNAMIC_ROOT / "person_0_0.csv",
    "Post": DYNAMIC_ROOT / "post_0_0.csv",
    "Organisation": STATIC_ROOT / "organisation_0_0.csv",
    "Place": STATIC_ROOT / "place_0_0.csv",
    "Tag": STATIC_ROOT / "tag_0_0.csv",
    "Tagclass": STATIC_ROOT / "tagclass_0_0.csv",
}

EDGE_SPECS: list[EdgeSpec] = [
    EdgeSpec(DYNAMIC_ROOT / "forum_containerOf_post_0_0.csv", "Forum", "containerOf", "Post"),
    EdgeSpec(DYNAMIC_ROOT / "comment_hasCreator_person_0_0.csv", "Comment", "commentHasCreator", "Person"),
    EdgeSpec(DYNAMIC_ROOT / "post_hasCreator_person_0_0.csv", "Post", "postHasCreator", "Person"),
    EdgeSpec(DYNAMIC_ROOT / "person_hasInterest_tag_0_0.csv", "Person", "hasInterest", "Tag"),
    EdgeSpec(DYNAMIC_ROOT / "forum_hasMember_person_0_0.csv", "Forum", "hasMember", "Person"),
    EdgeSpec(DYNAMIC_ROOT / "forum_hasModerator_person_0_0.csv", "Forum", "hasModerator", "Person"),
    EdgeSpec(DYNAMIC_ROOT / "comment_hasTag_tag_0_0.csv", "Comment", "commentHasTag", "Tag"),
    EdgeSpec(DYNAMIC_ROOT / "forum_hasTag_tag_0_0.csv", "Forum", "forumHasTag", "Tag"),
    EdgeSpec(DYNAMIC_ROOT / "post_hasTag_tag_0_0.csv", "Post", "postHasTag", "Tag"),
    EdgeSpec(STATIC_ROOT / "tag_hasType_tagclass_0_0.csv", "Tag", "hasType", "Tagclass"),
    EdgeSpec(DYNAMIC_ROOT / "comment_isLocatedIn_place_0_0.csv", "Comment", "commentIsLocatedIn", "Place"),
    EdgeSpec(STATIC_ROOT / "organisation_isLocatedIn_place_0_0.csv", "Organisation", "organisationIsLocatedIn", "Place"),
    EdgeSpec(DYNAMIC_ROOT / "person_isLocatedIn_place_0_0.csv", "Person", "personIsLocatedIn", "Place"),
    EdgeSpec(DYNAMIC_ROOT / "post_isLocatedIn_place_0_0.csv", "Post", "postIsLocatedIn", "Place"),
    EdgeSpec(STATIC_ROOT / "place_isPartOf_place_0_0.csv", "Place", "isPartOf", "Place"),
    EdgeSpec(STATIC_ROOT / "tagclass_isSubclassOf_tagclass_0_0.csv", "Tagclass", "isSubclassOf", "Tagclass"),
    EdgeSpec(DYNAMIC_ROOT / "person_knows_person_0_0.csv", "Person", "knows", "Person"),
    EdgeSpec(DYNAMIC_ROOT / "person_likes_comment_0_0.csv", "Person", "likeComment", "Comment"),
    EdgeSpec(DYNAMIC_ROOT / "person_likes_post_0_0.csv", "Person", "likePost", "Post"),
    EdgeSpec(DYNAMIC_ROOT / "comment_replyOf_comment_0_0.csv", "Comment", "replyOfComment", "Comment"),
    EdgeSpec(DYNAMIC_ROOT / "comment_replyOf_post_0_0.csv", "Comment", "replyOfPost", "Post"),
    EdgeSpec(DYNAMIC_ROOT / "person_studyAt_organisation_0_0.csv", "Person", "studyAt", "Organisation"),
    EdgeSpec(DYNAMIC_ROOT / "person_workAt_organisation_0_0.csv", "Person", "workAt", "Organisation"),
]

# Range indexes on properties with selective equality/range filters in
# query.py, the same set as FalkorDB. Node IDs are indexed before ingestion
# because edge loading looks up both endpoints by ID.
SECONDARY_INDEXES: list[tuple[str, str]] = [
    ("Place", "name"),
    ("Tag", "name"),
    ("Tagclass", "name"),
    ("Organisation", "name"),
    ("Person", "firstName"),
    ("Person", "lastName"),
    ("Comment", "length"),
]


def _iter_batches(rows: list[JsonBlob], batch_size: int) -> Iterable[list[JsonBlob]]:
    for start in range(0, len(rows), batch_size):
        yield rows[start : start + batch_size]


def _load_csv(path: Path) -> pl.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Missing CSV: {path}")
    return pl.read_csv(path, separator="|")


def _node_rows(df: pl.DataFrame) -> list[JsonBlob]:
    return df.rename({"id": "ID"}).to_dicts()


def _edge_rows(df: pl.DataFrame) -> list[JsonBlob]:
    src_key, dst_key, *prop_keys = df.columns
    return [
        {
            "src": row[src_key],
            "dst": row[dst_key],
            "props": {key: row[key] for key in prop_keys},
        }
        for row in df.iter_rows(named=True)
    ]


def create_index(conn: relate.Connection, label: str, prop: str) -> None:
    conn.execute(f"CREATE INDEX {label}_{prop} IF NOT EXISTS FOR (n:{label}) ON (n.{prop})")


def write_nodes(conn: relate.Connection, batch_size: int) -> None:
    for label, path in NODE_FILES.items():
        rows = _node_rows(_load_csv(path))
        query = f"UNWIND $rows AS row CREATE (n:{label}) SET n = row"
        for batch in _iter_batches(rows, batch_size):
            conn.execute(query, {"rows": batch})
        print(f"Loaded {len(rows)} nodes for label {label}", flush=True)


def write_edges(conn: relate.Connection, batch_size: int) -> None:
    for spec in EDGE_SPECS:
        rows = _edge_rows(_load_csv(spec.path))
        query = f"""
            UNWIND $rows AS row
            MATCH (src:{spec.src_label} {{ID: row.src}})
            MATCH (dst:{spec.dst_label} {{ID: row.dst}})
            CREATE (src)-[r:{spec.rel_type}]->(dst)
            SET r = row.props
        """
        for batch in _iter_batches(rows, batch_size):
            conn.execute(query, {"rows": batch})
        print(f"Loaded {len(rows)} edges for {spec.rel_type}", flush=True)


def print_counts(conn: relate.Connection) -> None:
    num_nodes = conn.execute("MATCH (n) RETURN count(n) AS c").single()["c"]
    num_rels = conn.execute("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
    print(f"Graph contains {num_nodes} nodes and {num_rels} relationships")


def main(batch_size: int) -> None:
    if RELATE_DB_PATH.exists():
        shutil.rmtree(RELATE_DB_PATH)
    # Read when the store opens. The graph is rebuilt from the CSVs on failure,
    # so only the checkpoint written by close() needs to be durable.
    os.environ.setdefault("RELATE_DURABILITY_MODE", "snapshot")
    conn = relate.connect(str(RELATE_DB_PATH))

    for label in NODE_FILES:
        create_index(conn, label, "ID")

    nodes_start = time.perf_counter()
    write_nodes(conn, batch_size)
    print(f"Nodes loaded in {time.perf_counter() - nodes_start:.4f}s", flush=True)

    edges_start = time.perf_counter()
    write_edges(conn, batch_size)
    print(f"Edges loaded in {time.perf_counter() - edges_start:.4f}s", flush=True)

    indexes_start = time.perf_counter()
    for label, prop in SECONDARY_INDEXES:
        create_index(conn, label, prop)
    print(f"Secondary indexes built in {time.perf_counter() - indexes_start:.4f}s", flush=True)

    print_counts(conn)

    checkpoint_start = time.perf_counter()
    conn.close()
    print(f"Checkpointed in {time.perf_counter() - checkpoint_start:.4f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser("Build Relate graph from files")
    parser.add_argument(
        "--batch_size",
        "-b",
        type=int,
        default=20_000,
        help="Batch size of rows to ingest at a time",
    )
    args = parser.parse_args()

    main(args.batch_size)
