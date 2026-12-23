# strands-multi-agent-loop-specs

The course creator from [multi-agent-loop-agents-cli](https://github.com/xbill9/multi-agent-loop-agents-cli) (researcher, judge, content builder, orchestrator over A2A), built on [Strands Agents](https://github.com/strands-agents/sdk-python) and Amazon Bedrock from the same YAML files. That repo turns the specs into ADK projects with Agents CLI; this one turns them into Strands projects with its own small generator.

```
specs/                 copied unchanged from multi-agent-loop-agents-cli (make sync; commit in specs.lock.json)
strands.yaml           what differs here: the Bedrock model and search tool, the region, the local ports
loopgen/template/      the shared runtime: A2A server, Bedrock model, the pipeline as a Strands Graph
        │  make generate
        ▼
build/<agent>/         four small projects: app/agent.py from the spec, the runtime, a Dockerfile
```

The specs name Google's model and search tool. `strands.yaml` maps them, so the YAML stays the same for every framework:

| In the specs | Here |
| --- | --- |
| `gemini-3-flash-preview` | `us.amazon.nova-2-lite-v1:0` on Amazon Bedrock |
| `google_search` | `nova_grounding`, Nova's built-in web search |

A model or tool with no entry there is an error.

## Results, 2026-12-23

The four containers on one machine, Nova 2 Lite in us-east-1, Strands 1.71.0, five trials per eval case (`results/20261223T203144Z-local/`):

| Agent | Metric | Passed |
| --- | --- | --- |
| researcher | searched the web | 20 of 20 |
| judge | gave the labeled verdict | 50 of 50 |
| content builder | course structure ok | 19 of 20 |

- ⚠️ The one miss is a coffee course with two `##` sections where the metric asks for three.
- 🟢 Four full runs (coffee, Tokyo 2020, curling, A2A agent cards) passed the judge in round one and wrote a course, in 14.2 to 18.5 s (`results/ask-local-*.json`).
- ⚠️ A failed round has been exercised in the offline tests only, not on Bedrock.
- ⚠️ This build runs locally. It has no AWS deployment yet.

## What a spec turns into

| Spec | ADK build (Agents CLI) | This build |
| --- | --- | --- |
| `instruction`, `description`, `model` | `Agent(...)`, `Gemini` | `strands.Agent(...)`, `BedrockModel` |
| `tools: [google_search]` | ADK's `google_search` | `nova_grounding` as a Bedrock system tool |
| `output_schema` | `output_schema=` | the same Pydantic model as `structured_output_model=` |
| `pipeline` steps | `SequentialAgent` | edges of one Strands `Graph` |
| `loop`, `max_iterations`, `exit_when` | `LoopAgent` with a state check | conditional edges back to the first agent of the loop |
| each leaf over A2A | `RemoteA2aAgent` | `A2AAgent`, same card path (`/a2a/app/.well-known/agent-card.json`) |
| `evals` | `agents-cli eval run` | `loopgen eval`: the same cases and code metrics |

A spec key the generator does not know is an error, so nothing in an agent spec is dropped without notice. Two parts of the pipeline schema are unsupported and also stop with an error: a loop inside a loop, and the same agent twice in one pipeline.

### How the loop runs

`Pipeline.next_agent` in `loopgen/template/pipeline.py` decides who goes next from the turns so far. The graph has an edge between every pair of agents, open only when its target is next, so each agent gets the original request plus the latest reply of every other agent that has run. From its second turn an agent also gets its own previous reply.

When `max_iterations` is used up without a pass, the content builder still runs, as in the ADK build. The final `/run` line says so: `"loops": {"research_loop": {"rounds": 3, "exited": false}}`.

### Web grounding under Strands

Bedrock runs `nova_grounding` inside the model call and streams the search as a tool block. Strands 1.70.0 takes that block for one of the agent's own tools, answers `Unknown tool: nova_grounding`, and calls the model again, which Bedrock rejects with a `ValidationException`. The `Bedrock` class in `loopgen/template/leaf.py` passes on the text, keeps the search queries for the evals, and drops the tool and citation blocks.

### Differences from the ADK build

- The orchestrator is plain HTTP: `POST /run` streams one JSON line per agent turn. Strands' `A2AServer` serves an `Agent`, and the orchestrator is a `Graph`. The leaves are A2A.
- `make eval` runs the metrics written in the specs. The LLM-graded response quality in the ADK results belongs to the Agents CLI template and is not run here.
- `project`, `region`, `deploy` and the Agents CLI settings in `specs/loop.yaml` are for Google Cloud and are ignored.
- The researcher's `description` comes from the spec as written, so its agent card says Google Search.

## Run it

You need Docker or `python3` with Strands, and AWS credentials (`aws login`) with access to Nova 2 Lite in us-east-1, including `bedrock:InvokeTool` for web grounding.

```bash
make up-docker      # the four agents on 127.0.0.1:8301-8304
make ask            # "Create a course about the history of coffee."
make eval TRIALS=5  # 18 eval cases, five times each
```

`make up-docker` mounts `~/.aws` in the containers. `make up` runs the agents with `python3` instead. Released Strands needs `a2a-sdk<0.4`, so on a machine with a newer one use `make up-docker`.

To change an agent, edit its YAML in multi-agent-loop-agents-cli and push, then `make sync generate` here. `make check` fails if `specs/` was edited in this repo or `build/` is stale.

## Tests

`make test` needs no credentials. It renders every spec, runs each generated leaf through Strands' Bedrock model with the API faked, and runs the generated pipeline over real A2A servers on 127.0.0.1 with a scripted model: pass on round one, fail then pass, three failed rounds, and a leaf that crashes. `make test-image` runs the pipeline and leaf tests inside the image on its pinned packages.

## Related

- [multi-agent-loop-agents-cli](https://github.com/xbill9/multi-agent-loop-agents-cli): the specs, and the ADK build
- [maf-multi-agent-loop-specs](https://github.com/xbill9/maf-multi-agent-loop-specs): the same specs on Microsoft Agent Framework
- [strands-multi-agent-loop-bedrock](https://github.com/xbill9/strands-multi-agent-loop-bedrock): the hand-written Strands loop on Amazon Nova 2 Lite and AgentCore

Agent instructions follow GoogleCloudPlatform/devrel-demos (Apache 2.0) by way of multi-agent-loop.
