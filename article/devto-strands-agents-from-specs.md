---
title: "Building Cross-Platform Agents From YAML: A Four-Agent Strands Loop on Bedrock AgentCore"
published: false
description: "The YAML specs behind a four-agent ADK loop generate a Strands Agents build for Amazon Bedrock AgentCore Runtime. A 19-line file maps the model and the search tool to Amazon Nova 2 Lite and web grounding, and the specs stay unchanged."
tags: aws, strands, agents, a2a
cover_image: https://raw.githubusercontent.com/xbill9/strands-multi-agent-loop-specs/main/article/devto-cover.ccc365ad.jpg
---

This article provides a step by step guide to generating a Strands Agents multi-agent loop from YAML specs and deploying it to Amazon Bedrock AgentCore Runtime. The specs were written for Google's ADK: a researcher, a judge, a content builder and an orchestrator. A small generator turns the same files into four Strands projects that run on Amazon Nova 2 Lite.

https://github.com/xbill9/strands-multi-agent-loop-specs

**158 lines of specs carry over unchanged, and a 19-line file maps them to AWS.** On AgentCore, 15 of 15 runs wrote a course, and 12 of 12 runs on ordinary topics passed the judge in round one. On a request that cannot be met, two of three runs went back for a second round of research. On the local machine, two runs used all three rounds without a pass, and a course was written anyway.

---

#### What Is Being Generated?

The specs come from [multi-agent-loop-agents-cli](https://github.com/xbill9/multi-agent-loop-agents-cli), which turns them into ADK projects on Cloud Run. That build is covered in [Agents From Specs](https://dev.to/gde/agents-from-specs-generating-a-four-agent-adk-loop-with-agents-cli-20-plan-and-apply-included-1l9e). The researcher and the judge take turns until the judge returns `pass`, for up to three rounds. The content builder then writes the course.

| In the spec | ADK build | Strands build |
| :--- | :--- | :--- |
| `instruction`, `model` | `Agent`, `Gemini` | `strands.Agent`, `BedrockModel` |
| `tools: [google_search]` | `google_search` | `nova_grounding` |
| `output_schema` | `output_schema=` | `structured_output_model=` |
| `loop`, `exit_when` | `LoopAgent` | conditional edges in a Strands `Graph` |
| Agent to agent calls | A2A | A2A, signed with SigV4 |

The generator, `loopgen`, is 832 lines of Python. Every generated agent also gets a copy of a shared runtime module: the A2A server and Bedrock model for the three workers, or the graph for the orchestrator.

---

#### At This Point You Should Have…

- An AWS account with Bedrock access to Amazon Nova 2 Lite in us-east-1, including `bedrock:InvokeTool` for web grounding
- AWS credentials on the machine (`aws login`)
- `python3` with Strands Agents, plus `git` and `make`

```bash
git clone https://github.com/xbill9/strands-multi-agent-loop-specs
cd strands-multi-agent-loop-specs
make install
make check
```

`make check` needs no credentials. It runs the linter and 21 offline tests, and confirms that the generated code matches the specs.

---

#### Step 1 — Map the Specs to AWS

The specs name Google's model and search tool. `strands.yaml` holds everything that differs on AWS:

```yaml
source: https://github.com/xbill9/multi-agent-loop-agents-cli

aws_region: us-east-1
models:
  gemini-3-flash-preview: us.amazon.nova-2-lite-v1:0
tools:
  google_search: nova_grounding  # Nova's built-in web search (US regions)

local_ports:
  researcher: 8301
  judge: 8302
  content_builder: 8303
  orchestrator: 8304
```

A model or tool with no entry in this file stops the generator with an error. So does a spec key it does not know, which means a new field in the specs cannot be dropped without notice.

---

#### Step 2 — Generate the Projects

```bash
make generate
```

The judge's spec has a prompt and an output schema. They become a Pydantic model and a Strands agent in `build/judge/app/agent.py`, shown here with the prompt and field descriptions left out:

```python
class JudgeFeedback(BaseModel):
    """Structured feedback from the Judge agent."""

    status: Literal["pass", "fail"]
    feedback: str


def make_agent(context_id: str) -> Agent:
    """One agent per A2A context, so conversations stay apart."""
    return Agent(
        name="judge",
        description="Evaluates research findings for completeness and accuracy.",
        model=Bedrock(MODEL),
        system_prompt=INSTRUCTION,
        structured_output_model=JudgeFeedback,
        callback_handler=None,
    )
```

The orchestrator's block becomes a declaration of the loop:

```python
research_loop = Loop(
    name="research_loop",
    agents=(
        "researcher",
        "judge",
    ),
    max_iterations=3,
    exit_when=ExitWhen(state="judge_feedback", field="status", equals="pass"),
)
```

---

#### Step 3 — Run the Loop as a Strands Graph

A Strands `Graph` has nodes and edges, and an edge can carry a condition. The runtime adds an edge between every pair of agents and opens only the one whose target runs next:

```python
for a in executors:
    for z in executors:
        if a != z:
            b.add_edge(a, z, condition=opens(z))
b.set_entry_point(self.entry)
b.set_max_node_executions(self.max_turns)
b.reset_on_revisit(True)
```

One function, `next_agent`, decides who runs next from the turns so far. It reads the judge's `status` field in Python with no model call, and the offline tests cover it without a graph or a network.

---

#### Step 4 — Plan an Edit

Change `max_iterations: 3` to `4` in the specs and ask for the diff:

```bash
make diff
```

```plaintext
  ~orchestrator/app/agent.py
--- build/orchestrator/app/agent.py
+++ specs/orchestrator/app/agent.py
@@ -7,7 +7,7 @@
 research_loop = Loop(
     name="research_loop",
     agents=("researcher", "judge",),
-    max_iterations=3,
+    max_iterations=4,
     exit_when=ExitWhen(state="judge_feedback", field="status", equals="pass"),
 )
 
1 file(s) in build/ would change
```

`build/` is committed, so a spec edit and the code it generates can be reviewed together. To keep an edit for every build, make it in the source repository and copy it here with `make sync`.

---

#### Step 5 — Apply to AgentCore Runtime

```bash
make apply
```

```plaintext
generated researcher, judge, content-builder, orchestrator in build/
code zip 46.9 MB -> s3://strands-spec-agentcore-ACCOUNT_ID-us-east-1/code/19a88680c17d7f90.zip
strands_spec_researcher: creating, which can take 10 minutes
strands_spec_judge: creating, which can take 10 minutes
strands_spec_content_builder: creating, which can take 10 minutes
strands_spec_orchestrator: creating, which can take 10 minutes
strands_spec_orchestrator: updated, version 2 READY
strands_spec_judge: updated, version 2 READY
strands_spec_content_builder: updated, version 2 READY
strands_spec_researcher: updated, version 2 READY

real	8m48.976s
```

One zip of code and arm64 wheels serves all four runtimes, with no container. The three workers are A2A runtimes and the orchestrator is an HTTP runtime. All four are created at once, then updated with their own URLs, because a runtime's URL contains an ARN that exists only after the create.

The zip is named by a hash of its sources. Running `make apply` again with no change takes about two seconds:

```plaintext
strands_spec_researcher: up to date, version 3 READY
strands_spec_orchestrator: up to date, version 3 READY
strands_spec_content_builder: up to date, version 3 READY
strands_spec_judge: up to date, version 3 READY

real	0m1.942s
```

A code change goes to all four runtimes, since they share the zip. That update took 4 minutes 29 seconds.

---

#### Step 6 — Check the Access

The runtimes have no other authorizer, so AgentCore accepts only calls signed with AWS credentials. The orchestrator signs its A2A calls with its role. Each worker's agent card, fetched both ways:

```plaintext
content_builder  agent card unsigned 403, signed 200
judge            agent card unsigned 403, signed 200
researcher       agent card unsigned 403, signed 200
```

---

#### 🔎 Tip: Handle Web Grounding's Tool Blocks

Bedrock runs `nova_grounding` inside the model call and streams the search as a tool block. Strands takes that block for one of the agent's own tools, cannot find it, and calls the model again. The `Bedrock` class in `leaf.py` passes on the text and drops the tool blocks. It also adds the cited pages at the end of the reply under `Sources:`, so the citations stay with the text.

---

#### 🔎 Tip: Filter the Model's Reasoning Out of the Reply

With web grounding on, Nova 2 Lite sometimes opens its reply with its reasoning as plain text in `<thinking>` tags. Without a filter, that happened in 2 of 9 runs on AgentCore, and the text went on to the judge as research. `leaf.py` drops a block that opens the reply and logs its size:

```plaintext
INFO loop.leaf dropped 3685 characters of thinking
```

With the filter, no reply in 30 runs contained the tag.

---

#### Step 7 — Make the Judge Say No

This prompt asks for something that does not exist: a course on a fictional company's staff handbook, "with exact quotes and page numbers from primary sources". One of the AgentCore runs, with the sources left out:

```plaintext
[researcher round 1, 5.4 s] There are no primary sources available for the 2031 internal staff handbook of the fictional Zorblatt Quillfeather Company. The provided sea
[judge round 1, 3.31 s] {"status":"fail","feedback":"The research findings confirm there are no primary sources available for the 2031 internal staff handbook of th
[researcher round 2, 9.49 s] Based on the research findings, here's a comprehensive framework for creating a course about the 2031 internal staff handbook of the fiction
[judge round 2, 2.16 s] {"status":"pass","feedback":"The researcher has provided a comprehensive and well-structured framework for creating a course about the ficti
[content_builder round 1, 16.82 s] # Course: Mastering the Zorblatt Quillfeather Company 2031 Internal Staff Handbook  ## Introduction to the Course  Welcome to the comprehens

37.28 s, loops {'research_loop': {'rounds': 2, 'exited': True}}, last reply from content_builder: 15004 chars
```

The loop did its job: the judge's feedback reached the researcher and a second round ran. The verdict is the weak spot. All three AgentCore runs of this prompt ended in a `pass`, with no primary source in any of them.

---

#### 🔎 Tip: Read the Loop's Exit Flag

When the rounds run out, the loop hands over to the content builder, as ADK's `LoopAgent` does. Two of the 15 local runs ended that way, one on the handbook and one on Tokyo's population in 2020. The Tokyo course says nothing about the three failed verdicts. The last line of the reply does:

```plaintext
"loops": {"research_loop": {"rounds": 3, "exited": false}}
```

A caller that publishes the course should check `exited` first.

---

#### Compare and Contrast

The same 15 prompts, five at a time, with Nova 2 Lite in both columns. The topics are coffee, Tokyo's population in 2020, curling, and A2A agent card fields, three runs each:

| | Agents on this machine | Agents on AgentCore |
| :--- | ---: | ---: |
| Courses written | 15 of 15 | 15 of 15 |
| Topics passed in round one | 11 of 12 | 12 of 12 |
| Median run, topics | 16.7 s | 23.6 s |
| Researcher, median call | 7.2 s | 8.9 s |
| Judge, median call | 1.3 s | 3.0 s |
| Content builder, median call | 7.0 s | 9.9 s |
| Runs that never passed | 2 of 15 | 0 of 15 |

The specs carry their own eval cases. They ran against the local agents, five trials per case:

| Agent | Check | Passed |
| :--- | :--- | ---: |
| Researcher | Searched the web | 20 of 20 |
| Judge | Verdict equals the label | 50 of 50 |
| Content builder | One title, three or more sections | 17 of 20 |

The three misses are coffee courses with one or two sections.

---

#### So, Which One?

Shared specs fit a team that runs the same agents on more than one cloud, or wants to compare frameworks with the prompts held constant. A prompt edit happens once and each build picks it up. For one Strands loop on one cloud, writing the agents by hand is less to maintain, and [A Strands Multi-Agent Loop on Bedrock AgentCore](https://dev.to/aws-builders/a-strands-multi-agent-loop-on-bedrock-agentcore-with-iam-between-every-agent-4m85) covers that version with a web app in front.

---

#### Summary

The goal of this article was to run a four-agent loop on Amazon Bedrock AgentCore from specs written for another framework. The key to the solution was a small mapping file for the model and the search tool, with a Strands `Graph` standing in for ADK's loop. The results were:

- 🟢 158 lines of specs unchanged, plus 19 lines of mapping, generate four Strands projects
- 🟢 Four AgentCore runtimes from one code zip in 8 minutes 49 seconds, with no container
- 🟢 15 of 15 runs on AgentCore wrote a course, a median of 23.6 s on ordinary topics
- 🟢 Unsigned calls get a 403
- 🟢 Judge evals: 50 of 50 correct verdicts
- ⚠️ Content builder evals: 17 of 20, with three courses short on sections
- ⚠️ Nova 2 Lite can put its reasoning in a grounded reply, so filter it
- ❌ The judge passed a request for quotes from a handbook that does not exist
- ❌ When every round fails, the course is still written; only the exit flag says so

Scope: one region (us-east-1), one model (`us.amazon.nova-2-lite-v1:0`), 15 runs per column on 2026-12-25. The local agents ran Strands Agents 1.66.0+pr3923 with a2a-sdk 1.4.0, and the AgentCore runtimes Strands Agents 1.71.0 with a2a-sdk 0.3.26, so the two columns differ in version as well as location. The evals ran on the local agents only. The facts in the generated courses were not checked.

The strategy for generating a Strands Agents loop from shared specs and deploying it to Bedrock AgentCore Runtime was validated with an incremental step by step approach.

---

#### References

- [strands-multi-agent-loop-specs on GitHub](https://github.com/xbill9/strands-multi-agent-loop-specs)
- [multi-agent-loop-agents-cli: the specs and the ADK build](https://github.com/xbill9/multi-agent-loop-agents-cli)
- [Strands Agents SDK for Python](https://github.com/strands-agents/sdk-python)
- [Deploy A2A servers in AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-a2a.html)
