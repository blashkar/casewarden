# casewarden

Permission-aware retrieval-augmented generation (RAG) and agent workflows over protected documents. Retrieval runs
under the asker's Postgres row-level security, so a document outside their grants never reaches a model; paused
workflows hold ids, never text; every citation is checked in code.

**All data is synthetic.** The example organisation, its people, cases, amounts and policies are invented for
this project.

```sh
make hooks    # secret, private-data and review-id checks before each commit
make check    # lint, types, tests and the private-data checks
```

## Licence

MIT
