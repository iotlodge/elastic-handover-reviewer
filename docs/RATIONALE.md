# Rationale

*Half-page rationale (PROJECT.md §19), updated with what the build and its evaluation actually showed.*

Engagement handover is a repeated team responsibility where unsupported completion claims can damage customer trust. Before responsibility moves to a customer or a support team, consultants must reconcile agreed deliverables, test results, operational documentation and acceptance records. This project is a practical place for AI to reduce that preparation time while leaving an accountable delivery lead in control of release.

**Elasticsearch is the working evidence backend, not a log destination.** It stores immutable, versioned evidence for each engagement and finds it with exact, scoped and paginated queries, so completeness never depends on a top-k search. Per-customer filtered aliases add isolation beneath the application's own filter. Elasticsearch also holds the requirements, assessments, create-only decision and export records, curator-approved team guidance, evaluation results, and an append-only stream of every run step. Concurrency, approval binding and freshness checks all rely on its document versioning.

**LangGraph gives the workflow explicit stages and a durable pause.** The pause survives process restarts. An inexpensive assessor (Claude Haiku 5.5) drafts claims with verbatim quotes, and an independent critic from another provider checks them. Code then decides everything that matters:
- a deterministic gate sets each requirement's status and the readiness;
- quotes are verified word for word;
- one bounded correction round is allowed;
- approval binds to the exact pack and evidence versions;
- export is refused if anything changed.

**What the evaluation showed.** Ten frozen scenarios were run three times each, with the expected answers human-reviewed before any tuning.
- **The cheap baseline already reads evidence well:** no false "ready" and no cross-customer leaks.
- **The hardened variant adds what the baseline structurally cannot do:** it caught a planted fabricated claim before release, withdrew an approval when evidence changed, and refused the stale export. It passed all 26 cases, at about one cent per assessment.
- **One design decision was changed because of the evidence.** Letting the cheap critic delete claims once blocked a genuinely ready pack from review. Its doubts now flag claims for the delivery lead instead, which also halved time and cost. A person can choose a stronger critic per run.
- **Semantic scores depend on the judge.** That is why judging never gates release, and why a human spot check remains part of the method.

**Deliberately excluded:** automatic customer communication, configuration changes, arbitrary document ingestion, and autonomous contractual acceptance. The data is synthetic and the handover template narrow, so behaviour stays inspectable. The result is a reusable team service whose trust rests on evidence, enforced controls and accountable review rather than persuasive prose. A secondary Elastic-native variant runs the same job on Elastic Cloud, with Workflows, tool-less Agent Builder agents and Elastic-hosted models. In its fully-in-Kibana form, the same rules run inside Elasticsearch, proven identical to the Python rules, so a tester needs only a Kibana login. It costs about 30 times more per assessment on today's hosted models (about $0.34). Its evaluation is still in progress.
