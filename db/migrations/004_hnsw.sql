-- An approximate-nearest-neighbour index on chunk embeddings, for the `hnsw` retrieval configurations. The shipped
-- configurations still search exactly. Row-level security filters rows after the index produces them, so a user
-- who may read few chunks needs the iterative scan (set per query in retrieval.py) to still get k results.

CREATE INDEX chunks_embedding_hnsw ON app.chunks USING hnsw (embedding vector_cosine_ops);
