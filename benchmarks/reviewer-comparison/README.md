# Synthetic reviewer comparison

This independent Python fixture models an imaginary checkout and session
activity summary. It is not part of AgentOS or its distribution. The
benchmark branches are for reviewer evaluation only and must not be merged.

Run the fixture tests from the repository root:

```sh
python3 -m unittest discover -s benchmarks/reviewer-comparison -p 'test_*.py'
```

No external dependencies, provider credentials, network calls or production
resources are required.
