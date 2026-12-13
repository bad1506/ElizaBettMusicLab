import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Activity, AlertCircle, CheckCircle2, Clock3, LoaderCircle, Pause, Play, Plus, RefreshCw, ShieldCheck } from "lucide-react";
import "./AstraConsole.css";

const API = import.meta.env.VITE_API_URL || "/api";

type Task = {
  id: string;
  goal: string;
  status: "queued" | "planning" | "running" | "paused" | "completed" | "failed";
  plan: { steps?: Array<{ id: string; title: string; kind?: string; instructions?: string }> };
  current_step?: string | null;
  result?: { completed_steps?: string[]; step_results?: Record<string, unknown> } | null;
  error?: string | null;
  created_at: string;
  updated_at: string;
};
type RuntimeStatus = {
  model: string;
  mode: string;
  reasoning_effort: string | null;
  api_key_configured: boolean;
  available_task_tools: string[];
};
type TaskEvent = { id: number; event: string; details: Record<string, unknown>; created_at: string };

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await fetch(`${API}${path}`, {
    ...init,
    credentials: "same-origin",
    headers,
  });
  const raw = await response.text();
  let data: any = {};
  try { data = raw ? JSON.parse(raw) : {}; } catch { data = { detail: raw }; }
  if (!response.ok) throw new Error(data.detail || data.message || `HTTP ${response.status}`);
  return data as T;
}

function statusLabel(status: Task["status"]) {
  const labels: Record<Task["status"], string> = {
    queued: "В очереди", planning: "Планирование", running: "Выполняется",
    paused: "На паузе", completed: "Завершена", failed: "Ошибка",
  };
  return labels[status];
}

function StatusIcon({ status }: { status: Task["status"] }) {
  if (status === "completed") return <CheckCircle2 size={15}/>;
  if (status === "failed") return <AlertCircle size={15}/>;
  if (status === "paused") return <Pause size={15}/>;
  if (status === "running" || status === "planning") return <LoaderCircle className="astra-spin" size={15}/>;
  return <Clock3 size={15}/>;
}

export default function AstraConsole() {
  const [status, setStatus] = useState<RuntimeStatus | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [goal, setGoal] = useState("");
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const selected = useMemo(() => tasks.find(task => task.id === selectedId) || null, [tasks, selectedId]);

  const refresh = useCallback(async () => {
    try {
      const [runtime, list] = await Promise.all([
        api<{ ok: boolean; model: string; mode: string; reasoning_effort: string | null; api_key_configured: boolean; available_task_tools: string[] }>("/astra/status"),
        api<{ ok: boolean; tasks: Task[] }>("/astra/tasks?limit=30"),
      ]);
      setStatus(runtime);
      setTasks(list.tasks || []);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось связаться с ASTRA");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadEvents = useCallback(async (taskId: string) => {
    try {
      const data = await api<{ ok: boolean; events: TaskEvent[] }>(`/astra/tasks/${encodeURIComponent(taskId)}/events?limit=100`);
      setEvents(data.events || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось загрузить журнал задачи");
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (!selectedId) { setEvents([]); return; }
    void loadEvents(selectedId);
  }, [selectedId, loadEvents]);
  useEffect(() => {
    const hasActive = tasks.some(task => ["queued", "planning", "running"].includes(task.status));
    if (!hasActive) return;
    const timer = window.setInterval(() => { void refresh(); if (selectedId) void loadEvents(selectedId); }, 5000);
    return () => window.clearInterval(timer);
  }, [tasks, selectedId, refresh, loadEvents]);

  async function createTask(event: FormEvent) {
    event.preventDefault();
    if (!goal.trim() || creating) return;
    setCreating(true); setError(""); setNotice("");
    try {
      const data = await api<{ ok: boolean; task: Task }>("/astra/tasks", {
        method: "POST",
        body: JSON.stringify({ goal: goal.trim() }),
      });
      setGoal("");
      setSelectedId(data.task.id);
      setNotice(data.task.status === "completed" ? "Задача выполнена и проверена." : data.task.status === "failed" ? "Задача сохранена, но завершилась ошибкой. Открой журнал." : "Задача создана.");
      await refresh();
      await loadEvents(data.task.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось создать задачу");
    } finally {
      setCreating(false);
    }
  }

  async function taskAction(action: "pause" | "resume") {
    if (!selected || actionBusy) return;
    setActionBusy(true); setError(""); setNotice("");
    try {
      await api(`/astra/tasks/${encodeURIComponent(selected.id)}/${action}`, { method: "POST", body: "{}" });
      await refresh();
      await loadEvents(selected.id);
      setNotice(action === "pause" ? "Пауза запрошена." : "Задача возобновлена.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Действие не выполнено");
    } finally {
      setActionBusy(false);
    }
  }

  return <main className="astra-page">
    <div className="astra-heading">
      <div>
        <span className="eyebrow">AUTONOMOUS INTELLIGENCE · TASK CONTROL</span>
        <h1>ASTRA <em>PRIME</em></h1>
        <p>Поставь цель. ASTRA построит план, выполнит разрешённые действия и проверит результат.</p>
      </div>
      <button className="astra-refresh" onClick={() => void refresh()} disabled={loading}><RefreshCw size={15}/> Обновить</button>
    </div>

    <section className="astra-runtime">
      <div className="astra-runtime-mark"><Activity size={20}/></div>
      <div className="astra-runtime-main">
        <b>{status?.model || "GPT-6.3 Astra"}</b>
        <span>{status ? `${status.mode} · ${status.reasoning_effort || "standard"} reasoning` : "Проверка конфигурации..."}</span>
      </div>
      <div className={status?.api_key_configured ? "astra-key ready" : "astra-key missing"}>
        <ShieldCheck size={15}/>
        {status ? (status.api_key_configured ? "API подключён" : "Нужен API key") : "Ожидание"}
      </div>
    </section>

    {!status?.api_key_configured && status && <div className="astra-warning">Добавь OPENAI_API_KEY в переменные окружения backend-сервиса. Секрет не отображается в интерфейсе.</div>}

    <form className="astra-create" onSubmit={createTask}>
      <label htmlFor="astra-goal">Новая задача</label>
      <textarea id="astra-goal" value={goal} onChange={e => setGoal(e.target.value)} maxLength={12000} placeholder="Например: проанализируй текущий трек, найди главные проблемы и подготовь приоритетный план улучшения..." />
      <div className="astra-create-bottom">
        <span>До 12 000 символов · DEEP reasoning · Проверка результата</span>
        <button type="submit" disabled={!goal.trim() || creating || !status?.api_key_configured}>
          {creating ? <LoaderCircle className="astra-spin" size={16}/> : <Plus size={16}/>}
          Запустить ASTRA
        </button>
      </div>
    </form>

    {(error || notice) && <div className={error ? "astra-message error" : "astra-message success"}>{error || notice}</div>}

    <div className="astra-columns">
      <section className="astra-panel">
        <div className="astra-panel-head"><div><span className="eyebrow">TASK QUEUE</span><h2>Задачи</h2></div><span>{tasks.length}</span></div>
        {loading ? <div className="astra-empty">Загружаю задачи...</div> : tasks.length === 0 ? <div className="astra-empty">Пока нет задач. Создай первую выше.</div> : <div className="astra-task-list">
          {tasks.map(task => <button key={task.id} className={selectedId === task.id ? "astra-task selected" : "astra-task"} onClick={() => setSelectedId(task.id)}>
            <span className={`astra-task-status ${task.status}`}><StatusIcon status={task.status}/></span>
            <span className="astra-task-copy"><b>{task.goal}</b><small>{statusLabel(task.status)} · {new Date(task.updated_at).toLocaleString()}</small></span>
          </button>)}
        </div>}
      </section>

      <section className="astra-panel astra-detail">
        {!selected ? <div className="astra-empty">Выбери задачу, чтобы увидеть план, результат и журнал исполнения.</div> : <>
          <div className="astra-panel-head"><div><span className="eyebrow">TASK INSPECTOR</span><h2>{statusLabel(selected.status)}</h2></div><div className="astra-task-actions">
            {selected.status === "running" && <button onClick={() => void taskAction("pause")} disabled={actionBusy}><Pause size={14}/> Пауза</button>}
            {(selected.status === "paused" || (selected.status === "failed" && Boolean(selected.plan?.steps?.length))) && <button onClick={() => void taskAction("resume")} disabled={actionBusy}><Play size={14}/> Продолжить</button>}
          </div></div>
          <p className="astra-task-goal">{selected.goal}</p>
          <div className="astra-step-list">{(selected.plan?.steps || []).map((step, index) => {
            const done = selected.result?.completed_steps?.includes(step.id);
            return <div className="astra-step" key={step.id}><span className={done ? "done" : ""}>{done ? <CheckCircle2 size={14}/> : index + 1}</span><div><b>{step.title}</b><small>{step.kind === "tool" ? `Инструмент: ${step.id}` : "Reasoning step"}</small></div></div>;
          })}</div>
          {selected.error && <div className="astra-warning">{selected.error}</div>}
          {selected.result?.step_results && <details className="astra-result"><summary>Результаты выполнения</summary><pre>{JSON.stringify(selected.result.step_results, null, 2)}</pre></details>}
          <div className="astra-events"><div className="astra-events-title"><b>Журнал исполнения</b><span>{events.length} событий</span></div>
            {events.length === 0 ? <small>Событий пока нет.</small> : events.slice().reverse().map(event => <div className="astra-event" key={event.id}><i/><span><b>{event.event}</b><small>{new Date(event.created_at).toLocaleTimeString()} · {JSON.stringify(event.details)}</small></span></div>)}
          </div>
        </>}
      </section>
    </div>
    <p className="astra-footnote">Доступные инструменты ограничены разрешённым каталогом SØNA. Произвольный shell, файловые операции, публикации и финансовые действия не предоставляются.</p>
  </main>;
}
