# Relate

**These are not LDBC Benchmark Results.** See the repository’s [benchmark status and provenance](../README.md#licensing-provenance-and-benchmark-status).

This section describes how to benchmark the social network data in [Relate](https://github.com/relatedb/relate), an embedded property-graph engine written in Rust that speaks Cypher 25. Relate keeps the whole graph in memory and persists it as a write-ahead log plus Parquet checkpoints in a store directory.

## Setup

Relate is an embedded database, so there is no server to run. The [`relate-db`](https://pypi.org/project/relate-db/) Python package is part of the project dependencies; run `uv sync --frozen` from the repository root.

The scripts are configured via environment variables:

- `RELATE_DB_PATH` (optional, defaults to `relate/ldbc_snb_sf1.relate`, a directory)
- `QUERY_TIMEOUT_SECONDS` (optional, defaults to `10`)

## Build graph

The script `build_graph.py` deletes any existing store at `RELATE_DB_PATH`, creates a range index on `ID` for each node label, then ingests the CSV files in batches with `UNWIND ... CREATE`. Edges look up both endpoints through the `ID` indexes. After ingestion it builds range indexes on the selectively filtered properties, prints the total node and relationship counts and closes the store, which writes a final checkpoint.

The secondary indexes are the same as FalkorDB's: `Place.name`, `Tag.name`, `Tagclass.name`, `Organisation.name`, `Person.firstName`, `Person.lastName` and `Comment.length`. As there, `Person.birthday` is not indexed because Q8 filters on `date(p.birthday)`.

The store is opened with the `snapshot` durability mode (`RELATE_DURABILITY_MODE`), which skips the per-statement WAL barrier: only completed checkpoints are durable, which is enough for a graph that is rebuilt from the CSVs.

```sh
uv run build_graph.py
```

## Execute queries

The query suite consists of the same 30 Cypher queries used for Neo4j, unchanged. They run on a read-only connection (`relate.connect(path, read_only=True)`), which loads the store once and refuses writes.

Run the full query suite using the provided script below.

```bash
uv run query.py
```

Run a subset by passing a comma-separated list of query numbers:

```bash
uv run query.py "1,2,6"
```

`QUERY_TIMEOUT_SECONDS` is applied with `Connection.statement_timeout`; a statement that runs longer fails with `TimeoutError`, as for the other engines.

### Run benchmark

Run from `relate/`:

```sh
uv run --frozen pytest benchmark_query.py \
  --benchmark-min-rounds=5 \
  --benchmark-min-time=0.000005 \
  --benchmark-max-time=1.0 \
  --benchmark-timer=time.perf_counter \
  --benchmark-calibration-precision=10 \
  --benchmark-warmup=off \
  --benchmark-warmup-iterations=5 \
  --benchmark-disable-gc \
  --benchmark-sort=fullname
```

## Results

Measured on **2026-12-20** with Relate 1.7.0 on an AMD Ryzen 9 6900HS (16 logical CPUs, 30 GiB RAM, Linux 7.1.3, Python 3.13.16) with the standard benchmark settings and the 10-second query timeout. This is a different machine from the Apple M5 used for the other engines, so Relate is not in the main comparison table.

[CLI output](../results/relate-1.7.0.txt) · [Raw benchmark JSON](../results/relate-1.7.0.json)

- The graph loads with the expected 3,181,724 nodes and 17,256,038 relationships. `build_graph.py` took about 20 minutes, 16 of them for the relationships, with a peak RSS of 9.4–9.7 GiB over two runs. The store takes 395 MiB on disk.
- Opening the store loads the whole graph into memory in about 27 seconds. `Connection.memory_usage()` then reports 6.2 GiB for the graph and indexes, and the process peaks at 9.3 GiB RSS. The benchmark opens the store once per session, outside the timed rounds.
- All 30 queries pass their assertions. The slowest is Q11 at 14.4 ms; 25 of the 30 average under 1 ms.
- Q30 averages 0.76 ms because Relate evaluates `COUNT(DISTINCT c.ID) > 0` as an existence check: `PROFILE` shows the expansion stopping after 233 neighbour walks. Returning the count itself (`COUNT(DISTINCT c.ID)`, 4,752 comments) walks 193.5 million neighbours and takes about 3.9 s on the same machine.

Ingestion uses the generic Cypher write path to mirror the Neo4j and FalkorDB loaders. Relate's bulk importer (`relate import`, a separate CLI) builds a store from CSV files in one streaming pass, but needs `neo4j-admin`-style headers.
