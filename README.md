# strands-multi-agent-loop-specs

The course creator from [multi-agent-loop-agents-cli](https://github.com/xbill9/multi-agent-loop-agents-cli) (researcher, judge, content builder, orchestrator over A2A), built on [Strands Agents](https://github.com/strands-agents/sdk-python) from the same YAML files. That repo turns the specs into ADK projects with Agents CLI; this one turns them into Strands projects with its own small generator.

```
specs/                 copied unchanged from multi-agent-loop-agents-cli (make sync; commit in specs.lock.json)
strands.yaml           what differs here: the Cloud Run service prefix and the local ports
loopgen/template/      the shared runtime: A2A server, Gemini model, the pipeline as a Strands Graph
        │  make generate
        ▼
build/<agent>/         four small projects: app/agent.py from the spec, the runtime, a Dockerfile
        │  make apply
        ▼
Cloud Run: strands-spec-researcher, -judge, -content-builder, -orchestrator (private)
```

## Results, 2026-12-23

`gemini-3-flash-preview` on Vertex AI, the four containers on one machine, five trials per eval case. The ADK rows are from [that repo's notes](https://github.com/xbill9/multi-agent-loop-agents-cli/blob/main/NOTES.md) (2026-12-18, local).

| Build | Judge gave the labeled verdict | Course structure ok | Researcher searched |
| --- | --- | --- | --- |
| ADK (Agents CLI) | 50 of 50 | 20 of 20 | 20 of 20 |
| Strands | 50 of 50 | 20 of 20 | 18 of 20 |
| Microsoft Agent Framework | 50 of 50 | 20 of 20 | 17 of 20 |

- ⚠️ The researcher sometimes answers from memory. The model decides whether to use Google Search, and calls through google-genai with no agent framework skipped it too.
- 🟢 Four full runs (coffee, Tokyo 2020, curling, A2A agent cards) all passed the judge in round one and wrote a course, in 37.0 to 42.1 s. Events: `results/ask-local-*.json`; evals: `results/20261223T195040Z-local/`.
- ⚠️ Cloud Run: `make apply` is written and has not been run.

## What a spec turns into

| Spec | ADK build (Agents CLI) | This build |
| --- | --- | --- |
| `instruction`, `description`, `model` | `Agent(...)`, `Gemini` | `strands.Agent(...)`, `GeminiModel` on Vertex AI |
| `tools: [google_search]` | ADK's `google_search` | Gemini's built-in Google Search through `gemini_tools` |
| `output_schema` | `output_schema=` | the same Pydantic model as Gemini's response schema |
| `pipeline` steps | `SequentialAgent` | edges of one Strands `Graph` |
| `loop`, `max_iterations`, `exit_when` | `LoopAgent` with a state check | conditional edges back to the first agent of the loop |
| each leaf over A2A | `RemoteA2aAgent` | `A2AAgent`, same card path (`/a2a/app/.well-known/agent-card.json`) |
| `deploy` | `agents-cli deploy` flags | `gcloud run deploy --source` flags |
| `evals` | `agents-cli eval run` | `loopgen eval`: the same cases and code metrics |

A spec key the generator does not know is an error, so nothing in a spec is dropped without notice. Two parts of the pipeline schema are unsupported and also stop with an error: a loop inside a loop, and the same agent twice in one pipeline.

### How the loop runs

`Pipeline.next_agent` in `loopgen/template/pipeline.py` decides who goes next from the turns so far. The graph has an edge between every pair of agents, open only when its target is next, so each agent gets the original request plus the latest reply of every other agent that has run. From its second turn an agent also gets its own previous reply.

When `max_iterations` is used up without a pass, the content builder still runs, as in the ADK build. The final `/run` line says so: `"loops": {"research_loop": {"rounds": 3, "exited": false}}`.

### `output_schema` is a response schema, not a tool

Strands' `structured_output_model` gives the model the schema as a tool to call. With it the judge gave the labeled verdict in 41 of 50 trials (`results/20261223T194445Z-local/`): all nine misses were good research it failed. The generated judge sends the schema as Gemini's response schema instead, and scores 50 of 50. The same split shows with google-genai alone, on the five "pass" cases six times each: 30 of 30 with the response schema, 20 of 30 with the tool.

### Differences from the ADK build

- The orchestrator is plain HTTP: `POST /run` streams one JSON line per agent turn. Strands' `A2AServer` serves an `Agent`, and the orchestrator is a `Graph`. The leaves are A2A.
- `make eval` runs the metrics written in the specs. The LLM-graded response quality in the ADK results belongs to the Agents CLI template and is not run here.
- `agents_cli`, `template` and `cloud_run_identity` in `specs/loop.yaml` configure Agents CLI and are ignored.

## Run it

You need Docker or `python3` with Strands, `gcloud`, application default credentials (`gcloud auth application-default login`) and a project with Vertex AI (`project` in `specs/loop.yaml`).

```bash
make up-docker      # the four agents on 127.0.0.1:8301-8304, in the images the deploy uses
make ask            # "Create a course about the history of coffee."
make eval TRIALS=5  # 18 eval cases, five times each

make plan           # what apply would change
make apply          # four private Cloud Run services
make ask TARGET=cloud
make destroy
```

`make up` runs the agents with `python3` instead. Released Strands needs `a2a-sdk<0.4` and `google-genai<3`, older than what current google-adk installs use, so on a machine that also has ADK use `make up-docker`.

To change an agent, edit its YAML in multi-agent-loop-agents-cli and push, then `make sync generate` here. `make check` fails if `specs/` was edited in this repo or `build/` is stale.

## Tests

`make test` needs no credentials. It renders every spec, and runs the generated pipeline over real A2A servers on 127.0.0.1 with a scripted model: pass on round one, fail then pass, three failed rounds, and a leaf that crashes. It also runs each generated leaf through its Gemini client with the API faked. `make test-image` runs the pipeline and leaf tests inside the image on its pinned packages.

## Related

- [multi-agent-loop-agents-cli](https://github.com/xbill9/multi-agent-loop-agents-cli): the specs, and the ADK build
- [maf-multi-agent-loop-specs](https://github.com/xbill9/maf-multi-agent-loop-specs): the same specs on Microsoft Agent Framework
- [strands-multi-agent-loop-bedrock](https://github.com/xbill9/strands-multi-agent-loop-bedrock): the hand-written Strands loop on Amazon Nova 2 Lite and AgentCore

Agent instructions follow GoogleCloudPlatform/devrel-demos (Apache 2.0) by way of multi-agent-loop.
