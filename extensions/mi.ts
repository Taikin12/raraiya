/**
 * Raraiya — Pi extension.
 *
 * The extension is a thin client over the `mi` CLI. It deliberately contains no
 * scientific logic: every number, every threshold, every record comes from the
 * harness, so the same behaviour is available to a web UI, a CI job, or a human
 * at a terminal.
 *
 * The one thing it does own is a gate: an agent that tries to shell out to a
 * compute command directly (ssh to the GPU box, micromamba, pw.x, a run_*.sh)
 * is stopped and pointed at `mi_plan` / `mi_run`. That is what keeps "agent
 * convenience" from turning into "agent submits a 12 hour DFT job".
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { isToolCallEventType } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { StringEnum } from "@earendil-works/pi-ai";
import { resolve } from "node:path";

const MI = process.env.MI_BIN ?? "mi";
const TIMEOUT_MS = 120_000;

type Exec = { stdout: string; stderr: string; code: number };

async function mi(pi: ExtensionAPI, args: string[], cwd: string): Promise<Exec> {
  const result = await pi.exec(MI, [...args, "--json"], { cwd, timeout: TIMEOUT_MS });
  return { stdout: result.stdout, stderr: result.stderr, code: result.code };
}

function parse<T>(exec: Exec, what: string): T {
  if (exec.code !== 0) {
    throw new Error(`${what} failed (exit ${exec.code}): ${(exec.stderr || exec.stdout).trim()}`);
  }
  try {
    return JSON.parse(exec.stdout) as T;
  } catch {
    throw new Error(`${what} returned non-JSON output: ${exec.stdout.slice(0, 400)}`);
  }
}

const text = (body: string, details: unknown = {}) => ({
  content: [{ type: "text" as const, text: body }],
  details,
});

export default function (pi: ExtensionAPI) {
  // ---------------------------------------------------------------- read

  pi.registerTool({
    name: "mi_status",
    label: "MI status",
    description:
      "Show the current project's stages, how many records and metrics it has, and where it lives. Start here.",
    promptSnippet: "Inspect the MI project (stages, record counts).",
    parameters: Type.Object({}),
    async execute(_id, _params, _signal, _onUpdate, ctx) {
      const out = await mi(pi, ["status"], ctx.cwd);
      const data = parse<Record<string, unknown>>(out, "mi status");
      const stages = (data.stages as string[]) ?? [];
      return text(
        [
          `Project: ${data.project} (${data.root})`,
          `Stages: ${stages.join(", ") || "(none)"}`,
          `Records: ${data.records}  Metrics: ${data.metrics}  Executions: ${data.executions}`,
        ].join("\n"),
        data,
      );
    },
  });

  pi.registerTool({
    name: "mi_workspace",
    label: "MI workspace",
    description:
      "List the workspace's projects and whether each is configured. Use it to find out which project the user means when they name one.",
    promptSnippet: "List workspace projects.",
    promptGuidelines: [
      "Call mi_workspace before assuming a project name; the workspace lists the real members.",
    ],
    parameters: Type.Object({}),
    async execute(_id, _params, _signal, _onUpdate, ctx) {
      const out = await pi.exec(MI, ["workspace", "--json"], { cwd: ctx.cwd, timeout: TIMEOUT_MS });
      if (out.code !== 0) {
        return text("No workspace here (no mi.workspace.toml).", { workspace: null });
      }
      const data = JSON.parse(out.stdout) as Record<string, unknown>;
      const members = (data.members as Array<Record<string, unknown>>) ?? [];
      return text(
        [`${data.workspace} (${data.root})`,
         ...members.map((m) => `${m.ok ? "ok  " : "FAIL"} ${m.name}${m.ok ? "" : ` — ${m.error}`}`)]
          .join("\n"),
        data,
      );
    },
  });

  pi.registerTool({
    name: "mi_new",
    label: "MI new project",
    description:
      "Scaffold a new project (mi.toml, plugin stub, example stage). Produces something that already runs with `mi status`.",
    promptSnippet: "Create a new mi project.",
    parameters: Type.Object({
      name: Type.String(),
      path: Type.Optional(Type.String({ description: "Directory (default: ./<name>)" })),
      plugin: Type.Optional(Type.String({ description: "Custom plugin name to stub out" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["new", String(params.name)];
      if (params.path) args.push(String(params.path));
      if (params.plugin) args.push("--plugin", String(params.plugin));
      const ok = await ctx.ui.confirm(
        "Create project?",
        `${params.name}${params.path ? ` at ${params.path}` : ""}`,
      );
      if (!ok) return text("Cancelled.", { created: false });
      const out = await mi(pi, args, ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      const data = JSON.parse(out.stdout) as Record<string, unknown>;
      return text(`created ${data.project} at ${data.root}`, data);
    },
  });

  pi.registerTool({
    name: "mi_records",
    label: "MI records",
    description:
      "List records, or the series for one metric across all records. Use this to answer 'what do we know about X'.",
    promptSnippet: "Query recorded results by metric (dG_H, D, Ea, ...).",
    parameters: Type.Object({
      metric: Type.Optional(Type.String({ description: "Metric name, e.g. dG_H. Omit to list records." })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = params.metric ? ["records", "--metric", params.metric] : ["records"];
      const out = await mi(pi, args, ctx.cwd);
      const rows = parse<Array<Record<string, unknown>>>(out, "mi records");
      if (!rows.length) return text("No records yet. Import or run a stage first.", { rows });
      const lines = rows.map((r) => {
        if ("value" in r) {
          const sd = r.sd == null ? "" : ` ± ${Number(r.sd).toPrecision(2)}`;
          return `${r.record}  ${Number(r.value).toPrecision(4)} ${r.unit ?? ""}${sd}`;
        }
        return `${r.id}  [${r.stage}] ${r.status}`;
      });
      return text(lines.join("\n"), { rows });
    },
  });

  pi.registerTool({
    name: "mi_record",
    label: "MI record",
    description:
      "Show one record including its parameters, all metrics, and the execution it came from (git rev, host, argv).",
    promptSnippet: "Show full detail and provenance for one record.",
    parameters: Type.Object({
      id: Type.String({ description: "Record id, e.g. screen/model-a/Ni_111/H" }),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const out = await mi(pi, ["record", params.id], ctx.cwd);
      const data = parse<Record<string, unknown>>(out, "mi record");
      const metrics = (data.metrics as Array<Record<string, unknown>>) ?? [];
      const env = (data.env as Record<string, unknown>) ?? {};
      return text(
        [
          `${data.record}  [${data.stage}]`,
          `params: ${JSON.stringify(data.params)}`,
          ...metrics.map((m) => `  ${m.name} = ${m.value} ${m.unit ?? ""}${m.sd != null ? ` ± ${m.sd}` : ""}`),
          `exec: ${data.exec}`,
          `env: ${JSON.stringify(env)}`,
        ].join("\n"),
        data,
      );
    },
  });

  // ---------------------------------------------------------------- plan / run

  pi.registerTool({
    name: "mi_plan",
    label: "MI plan",
    description:
      "Dry-run one or more stages: shows the exact command, target host, estimated minutes, and whether approval is needed. Always call this before mi_run.",
    promptSnippet: "Dry-run stages to see cost and whether approval is needed.",
    promptGuidelines: [
      "Call mi_plan before mi_run so the user can see the estimated cost.",
      "Use mi_run (not bash) to execute any MI calculation; direct shell commands will be blocked.",
    ],
    parameters: Type.Object({
      stage: Type.Array(Type.String(), { description: "Stage names, e.g. [\"screen\"]" }),
      set: Type.Optional(Type.Record(Type.String(), Type.String(), { description: "Parameter overrides" })),
      items: Type.Optional(Type.Number({ description: "How many items the stage will process" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["plan", ...params.stage];
      for (const [k, v] of Object.entries(params.set ?? {})) args.push("--set", `${k}=${v}`);
      if (params.items) args.push("--items", String(params.items));
      const out = await mi(pi, args, ctx.cwd);
      const steps = parse<Array<Record<string, unknown>>>(out, "mi plan");
      const total = steps.reduce((n, s) => n + Number(s.estimated_min ?? 0), 0);
      const lines = steps.map(
        (s) => `${s.allowed ? "ok" : "NO"}  ${s.stage}  ${s.estimated_min} min  ${s.reason}\n    $ ${(s.argv as string[]).join(" ")}`,
      );
      return text([...lines, `total ≈ ${total.toFixed(0)} min`].join("\n"), { steps, total });
    },
  });

  pi.registerTool({
    name: "mi_run",
    label: "MI run",
    description:
      "Execute stages, collecting each result into records. Requires interactive approval when the policy says the run is heavy.",
    promptSnippet: "Run MI stages (the only sanctioned way to compute).",
    parameters: Type.Object({
      stage: Type.Array(Type.String(), { description: "Stage names" }),
      set: Type.Optional(Type.Record(Type.String(), Type.String())),
      items: Type.Optional(Type.Number()),
      dry_run: Type.Optional(Type.Boolean({ description: "Plan only; do not execute" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["run", ...params.stage];
      for (const [k, v] of Object.entries(params.set ?? {})) args.push("--set", `${k}=${v}`);
      if (params.items) args.push("--items", String(params.items));
      if (params.dry_run) args.push("--dry-run");

      const planned = await mi(pi, ["plan", ...params.stage], ctx.cwd);
      const steps = parse<Array<Record<string, unknown>>>(planned, "mi plan");
      const total = steps.reduce((n, s) => n + Number(s.estimated_min ?? 0), 0);

      if (!params.dry_run) {
        const ok = await ctx.ui.confirm(
          "Run MI stages?",
          `${params.stage.join(" → ")} on ${steps.map((s) => s.target).join(", ")}\nEstimated ~${total.toFixed(0)} min.`,
        );
        if (!ok) return text("Cancelled by user.", { cancelled: true });
      }

      const out = await mi(pi, args, ctx.cwd);
      if (out.code === 2) {
        return {
          ...text(
            `Refused by policy: ${(out.stdout || out.stderr).trim()}\n\n` +
              "A heavy run needs approval. Ask the user to confirm, then call mi_approve and retry.",
            { refused: true },
          ),
          isError: true,
        };
      }
      if (out.code !== 0) {
        throw new Error(`mi run failed (exit ${out.code}): ${(out.stderr || out.stdout).trim().slice(0, 800)}`);
      }
      const finished = out.stdout
        .trim()
        .split("\n")
        .filter(Boolean)
        .map((line) => {
          try {
            return JSON.parse(line) as Record<string, unknown>;
          } catch {
            return { raw: line };
          }
        });
      return text(`Finished: ${JSON.stringify(finished)}`, { finished });
    },
  });

  pi.registerTool({
    name: "mi_approve",
    label: "MI approve",
    description:
      "Grant time-limited approval for a specific heavy run. Only use after the user explicitly agrees to the estimated cost.",
    promptSnippet: "Approve one heavy run (bounded, fingerprinted).",
    parameters: Type.Object({
      stage: Type.String(),
      set: Type.Optional(Type.Record(Type.String(), Type.String())),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const ok = await ctx.ui.confirm(
        "Approve heavy run?",
        `Approving ${params.stage} allows one run of this exact configuration for 30 minutes.`,
      );
      if (!ok) return text("Approval declined.", { approved: false });
      const args = ["approve", params.stage];
      for (const [k, v] of Object.entries(params.set ?? {})) args.push("--set", `${k}=${v}`);
      const out = await mi(pi, args, ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      return text(out.stdout.trim() || `approved ${params.stage}`, { approved: true });
    },
  });

  // ---------------------------------------------------------------- propose

  pi.registerTool({
    name: "mi_propose",
    label: "MI propose",
    description:
      "Suggest the next measurements with a Gaussian-process model. Writes proposals (not results); a human approves before anything runs.",
    promptSnippet: "Propose next candidates with Bayesian optimisation.",
    promptGuidelines: [
      "Use mi_propose when asked what to try next; it reads recorded metrics and writes proposals.",
      "mi_propose never runs a calculation. Show the predicted values and ask before mi_run.",
    ],
    parameters: Type.Object({
      metric: Type.Optional(Type.String({ description: "Metric to improve, e.g. dG_H" })),
      n: Type.Optional(Type.Number({ description: "Number of proposals (default 5)" })),
      dry_run: Type.Optional(Type.Boolean({ description: "Show proposals without writing them" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["propose"];
      if (params.metric) args.push("--metric", params.metric);
      if (params.n) args.push("--n", String(params.n));
      if (params.dry_run) args.push("--dry-run");
      const out = await mi(pi, args, ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      const data = parse<Record<string, unknown>>(out, "mi propose");
      const items = (data.proposals as Array<Record<string, unknown>>) ?? [];
      const metric = String(data.metric);
      const lines = items.map((p) => {
        const pred = p.predicted as Record<string, number>;
        return `${String(p.title).padEnd(28)}  EI=${pred.ei.toFixed(4)}  pred=${pred[metric].toFixed(3)} ± ${pred.sd.toFixed(3)}`;
      });
      return text(
        [`${metric} (${data.direction}), ${data.observations} observations`, ...lines].join("\n"),
        data,
      );
    },
  });

  pi.registerTool({
    name: "mi_proposals",
    label: "MI proposals",
    description: "List proposals and their status (proposed / approved / running / done / rejected).",
    promptSnippet: "List pending and decided proposals.",
    parameters: Type.Object({
      status: Type.Optional(Type.String({ description: "Filter by status" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["proposals"];
      if (params.status) args.push("--status", params.status);
      const out = await mi(pi, args, ctx.cwd);
      const rows = parse<Array<Record<string, unknown>>>(out, "mi proposals");
      if (!rows.length) return text("No proposals.", { rows });
      return text(
        rows.map((r) => `${String(r.status).padEnd(9)} ${r.id}  ${r.title}`).join("\n"),
        { rows },
      );
    },
  });

  pi.registerTool({
    name: "mi_promote",
    label: "MI promote",
    description:
      "Approve or reject a proposal. Approving a proposal does not run it; it records the decision.",
    promptSnippet: "Approve or reject a proposal.",
    parameters: Type.Object({
      id: Type.String(),
      status: StringEnum(["approved", "rejected", "running", "done"] as const),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const out = await mi(pi, ["promote", String(params.id), String(params.status)], ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      return text(`${String(params.id)} → ${String(params.status)}`, { ok: true });
    },
  });

  // ---------------------------------------------------------------- report

  pi.registerTool({
    name: "mi_report",
    label: "MI report",
    description:
      "Generate a lab note (Markdown) from recorded metrics, optionally a slide deck. Numbers are pulled from records; you only supply framing.",
    promptSnippet: "Write a note/deck from recorded metrics.",
    promptGuidelines: [
      "Use mi_report for summaries instead of typing numbers yourself; it reads values from records.",
    ],
    parameters: Type.Object({
      metric: Type.Optional(Type.String()),
      title: Type.Optional(Type.String()),
      out: Type.Optional(Type.String({ description: "Output path for the note (.md)" })),
      deck: Type.Optional(Type.String({ description: "Optional deck output path (.md)" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["report"];
      if (params.metric) args.push("--metric", params.metric);
      if (params.title) args.push("--title", params.title);
      if (params.out) args.push("--out", resolve(ctx.cwd, params.out));
      if (params.deck) args.push("--deck", resolve(ctx.cwd, params.deck));
      const out = await mi(pi, args, ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      return text(out.stdout.trim(), { stdout: out.stdout });
    },
  });

  // ---------------------------------------------------------------- new in Wave 3/4

  pi.registerTool({
    name: "mi_note",
    label: "MI note",
    description: "Save a plan/summary as a project note.",
    promptSnippet: "Save a plan or summary as a note.",
    promptGuidelines: [
      "Use mi_note for prose and plans; every number must already exist in mi_brief, mi_records or mi_record.",
      "A note is not evidence and creates no metric or record; results come only from mi_run.",
    ],
    parameters: Type.Object({
      title: Type.String({ description: "Note title" }),
      body: Type.String({ description: "Markdown body; use only numbers from the brief or records" }),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const out = await mi(pi, ["note", "--new", String(params.title), "--body", String(params.body)], ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      const data = parse<Record<string, unknown>>(out, "mi note");
      return text(`created notes/${data.id}.md — ${data.title}`, data);
    },
  });

  pi.registerTool({
    name: "mi_curate",
    label: "MI curate",
    description:
      "Normalise a raw CSV into records: alias the columns, convert units, flag physically impossible values, and write a report. Values outside the plugin's range are dropped from the records but kept in the report.",
    promptSnippet: "Turn a raw CSV into records with a QC report.",
    promptGuidelines: [
      "Use mi_curate for a CSV of measurements instead of editing records by hand; it never drops a value silently.",
    ],
    parameters: Type.Object({
      source: Type.String({ description: "path to the CSV, relative to the project" }),
      stage: Type.Optional(Type.String({ description: "stage name for the records (default: curated)" })),
      unit: Type.Optional(Type.Array(Type.String(), { description: "name=unit conversions, e.g. [\"Ea=eV\"]" })),
      bounds: Type.Optional(Type.Array(Type.String(), { description: "metric=lo,hi physical ranges" })),
      dry_run: Type.Optional(Type.Boolean()),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["curate", String(params.source)];
      if (params.stage) args.push("--stage", String(params.stage));
      for (const u of params.unit ?? []) args.push("--unit", String(u));
      for (const b of params.bounds ?? []) args.push("--bounds", String(b));
      if (params.dry_run) args.push("--dry-run");
      const out = await mi(pi, args, ctx.cwd);
      if (out.code !== 0) throw new Error((out.stderr || out.stdout).trim());
      const data = parse<Record<string, unknown>>(out, "mi curate");
      return text(
        `${data.records} records from ${data.rows_in} rows · ` +
        `${data.issues} issues · ${data.dropped} dropped\nreport: ${data.report}`,
        data,
      );
    },
  });

  pi.registerTool({
    name: "mi_cite",
    label: "MI cite",
    description:
      "Resolve {{cite:KEY}} against Zotero. A key that Zotero does not return stays visible in the text; nothing is invented.",
    promptSnippet: "Resolve citations, or list the local cache.",
    promptGuidelines: [
      "Use mi_cite before writing any reference; never type a citation key you have not resolved.",
    ],
    parameters: Type.Object({
      check: Type.Optional(Type.String({ description: "text containing {{cite:KEY}}" })),
      refresh: Type.Optional(Type.Array(Type.String(), { description: "keys to look up and cache" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const args = ["cite"];
      if (params.check) args.push("--check", String(params.check));
      if (params.refresh?.length) args.push("--refresh", params.refresh.join(","));
      const out = await mi(pi, args, ctx.cwd);
      const data = parse<Record<string, unknown>>(out, "mi cite");
      if (Array.isArray(data)) {
        const rows = data as Array<Record<string, unknown>>;
        return text(rows.length ? rows.map((r) => `${r.key}  ${r.title}`).join("\n") : "(cache is empty)",
                    { rows });
      }
      const bibliography = (data.bibliography as string[]) ?? [];
      const unresolved = (data.unresolved as string[]) ?? [];
      return text(
        [String(data.body ?? ""), ...bibliography.map((b) => `  ${b}`),
         unresolved.length ? `unresolved: ${unresolved.join(", ")}` : ""]
          .filter(Boolean).join("\n"),
        data,
      );
    },
  });

  // ---------------------------------------------------------------- gate

  const COMPUTE_PATTERNS: Array<[RegExp, string]> = [
    [/\bssh\s+\S*(gpu-box|compute|gpu)\b/i, "ssh to the compute box"],
    [/\bmicromamba\s+run\b/i, "micromamba environment"],
    [/\bpython[0-9.]*\s+scripts\/(screen|build_|place_|run_|analyze_)/i, "MI python script"],
    [/\bbash\s+scripts\/run_\w+\.sh/i, "MI run_*.sh script"],
    [/\bpw\.x\b|\bmpirun\b|\borca\b/i, "DFT engine"],
  ];

  pi.on("tool_call", async (event, ctx) => {
    if (!isToolCallEventType("bash", event)) return;
    const command = String(event.input.command ?? "");
    for (const [pattern, what] of COMPUTE_PATTERNS) {
      if (!pattern.test(command)) continue;
      const ok = await ctx.ui.confirm(
        "Bypassing the harness",
        `This looks like direct compute (${what}).\n\n${command.slice(0, 300)}\n\n` +
          "Running it here skips provenance and policy. Prefer mi_plan → mi_run. Allow anyway?",
      );
      if (!ok) {
        return {
          block: true,
          reason:
            "Blocked: compute must go through the MI harness so results are recorded. " +
            "Use mi_plan then mi_run instead.",
        };
      }
    }
  });

  pi.on("session_start", async (_event, ctx) => {
    const out = await mi(pi, ["status"], ctx.cwd).catch(() => null);
    if (!out || out.code !== 0) {
      ctx.ui.notify("mi: no project here (no mi.toml found)", "warning");
      return;
    }
    try {
      const data = JSON.parse(out.stdout) as Record<string, unknown>;
      ctx.ui.setStatus("mi", `${data.project}: ${data.records} records`);
    } catch {
      /* status is cosmetic; never block startup */
    }
  });
}
