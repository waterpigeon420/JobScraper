import axios from 'axios';
import {
  AlertTriangle,
  Briefcase,
  CalendarDays,
  ExternalLink,
  Filter,
  History,
  Link as LinkIcon,
  MapPin,
  RefreshCw,
  Search,
} from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || 'http://localhost:8000/api',
});

const actionLabels = {
  not_applied: 'Not Applied',
  applied: 'Applied',
  broken_or_deleted: 'Broken/Deleted',
};

const resultLabels = {
  none: 'None',
  rejected: 'Rejected',
  ghosted: 'Ghosted',
  interview: 'Interview',
};

const actionOptions = Object.entries(actionLabels);
const resultOptions = Object.entries(resultLabels);

function formatDate(value) {
  if (!value) return 'Unknown';
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  }).format(new Date(value));
}

function formatDateTime(value) {
  if (!value) return 'Unknown';
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }).format(new Date(value));
}

function daysSince(value) {
  if (!value) return null;
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) return null;
  const diff = Date.now() - then;
  return Math.max(0, Math.floor(diff / 86400000));
}

function statusAge(job) {
  if (job.action_status === 'not_applied') {
    const days = daysSince(job.last_seen);
    return {
      label: days === 0 ? 'scraped today' : `${days}d since scraped`,
      tone: days != null && days >= 7 ? 'warn' : 'neutral',
    };
  }
  const basis = job.status_updated_at || job.applied_at;
  const days = daysSince(basis);
  const action = actionLabels[job.action_status] || job.action_status;
  return {
    label: days === 0 ? `${action} today` : `${days}d since ${action}`,
    tone: days != null && days >= 14 ? 'warn' : 'neutral',
  };
}

function salary(job) {
  if (job.salary_min == null && job.salary_max == null) return null;
  const min = job.salary_min == null ? '?' : job.salary_min.toLocaleString();
  const max = job.salary_max == null ? '?' : job.salary_max.toLocaleString();
  return `${min}-${max} ${job.salary_currency || ''}`.trim();
}

function badgeClass(kind) {
  if (kind === 'apply' || kind === 'strong_fit') return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (kind === 'review' || kind === 'good_fit') return 'bg-sky-50 text-sky-700 border-sky-200';
  if (kind === 'reach' || kind === 'reasonable_fit') return 'bg-amber-50 text-amber-700 border-amber-200';
  if (kind === 'skip') return 'bg-zinc-100 text-zinc-700 border-zinc-200';
  return 'bg-white text-zinc-700 border-zinc-200';
}

function App() {
  const [tab, setTab] = useState('jobs');
  const [jobs, setJobs] = useState([]);
  const [runs, setRuns] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [filters, setFilters] = useState({
    action_status: 'not_applied',
    result_status: 'none',
    include_archived: false,
    run_id: '',
    company: '',
    location: '',
    url_type: '',
    min_deepseek_score: '',
    min_embedding_score: '',
    has_salary: '',
  });

  const params = useMemo(() => {
    const query = { limit: 100 };
    for (const [key, value] of Object.entries(filters)) {
      if (value !== '' && value !== false) query[key] = value;
    }
    return query;
  }, [filters]);

  async function loadJobs() {
    setLoading(true);
    setError('');
    try {
      const response = await api.get('/review/jobs', { params });
      setJobs(response.data.items);
      setTotal(response.data.total);
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load jobs');
    } finally {
      setLoading(false);
    }
  }

  async function loadRuns() {
    try {
      const response = await api.get('/review/runs');
      setRuns(response.data);
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load runs');
    }
  }

  useEffect(() => {
    loadJobs();
  }, [params]);

  useEffect(() => {
    loadRuns();
  }, []);

  async function patchJob(jobId, patch) {
    const response = await api.patch(`/review/jobs/${jobId}/status`, patch);
    setJobs((items) => items.map((item) => (item.id === jobId ? response.data : item)));
  }

  function updateFilter(name, value) {
    setFilters((current) => {
      if (name === 'include_archived' && value === true) {
        return { ...current, include_archived: true, action_status: '', result_status: '' };
      }
      if (name === 'include_archived' && value === false) {
        return { ...current, include_archived: false, action_status: 'not_applied', result_status: 'none' };
      }
      return { ...current, [name]: value };
    });
  }

  function openRun(runId) {
    setTab('jobs');
    setFilters((current) => ({
      ...current,
      include_archived: true,
      run_id: runId,
      action_status: '',
      result_status: '',
    }));
  }

  return (
    <main className="min-h-screen">
      <header className="border-b border-zinc-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-col gap-4 px-5 py-5 md:flex-row md:items-center md:justify-between">
          <div>
            <h1 className="text-2xl font-semibold tracking-normal text-zinc-950">Job Scout Review</h1>
            <p className="mt-1 text-sm text-zinc-600">
              Review fresh leads, track application outcomes, and revisit older scrapes.
            </p>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setTab('jobs')}
              className={`inline-flex items-center gap-2 rounded-md border px-3 py-2 text-sm ${
                tab === 'jobs' ? 'border-zinc-950 bg-zinc-950 text-white' : 'border-zinc-300 bg-white text-zinc-800'
              }`}
            >
              <Briefcase size={16} />
              Jobs
            </button>
            <button
              type="button"
              onClick={() => setTab('runs')}
              className={`inline-flex items-center gap-2 rounded-md border px-3 py-2 text-sm ${
                tab === 'runs' ? 'border-zinc-950 bg-zinc-950 text-white' : 'border-zinc-300 bg-white text-zinc-800'
              }`}
            >
              <History size={16} />
              Runs
            </button>
            <button
              type="button"
              onClick={() => {
                loadJobs();
                loadRuns();
              }}
              className="inline-flex items-center gap-2 rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm text-zinc-800"
              title="Refresh"
            >
              <RefreshCw size={16} />
            </button>
          </div>
        </div>
      </header>

      <section className="mx-auto max-w-7xl px-5 py-5">
        {tab === 'jobs' ? (
          <>
            <FilterPanel filters={filters} runs={runs} updateFilter={updateFilter} total={total} />
            {error ? (
              <div className="mt-4 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
                {error}
              </div>
            ) : null}
            <div className="mt-4 grid gap-3">
              {loading ? <div className="rounded-md border border-zinc-200 bg-white p-5">Loading jobs...</div> : null}
              {!loading && jobs.length === 0 ? (
                <div className="rounded-md border border-zinc-200 bg-white p-5 text-zinc-600">
                  No jobs match the current filters.
                </div>
              ) : null}
              {jobs.map((job) => (
                <JobCard key={job.id} job={job} patchJob={patchJob} />
              ))}
            </div>
          </>
        ) : (
          <RunsView runs={runs} openRun={openRun} />
        )}
      </section>
    </main>
  );
}

function FilterPanel({ filters, runs, updateFilter, total }) {
  return (
    <section className="rounded-md border border-zinc-200 bg-white p-4">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-sm font-medium text-zinc-900">
          <Filter size={16} />
          Filters
        </div>
        <div className="text-sm text-zinc-500">{total} matching jobs</div>
      </div>
      <div className="grid gap-3 md:grid-cols-4">
        <Select
          label="Action"
          value={filters.action_status}
          onChange={(value) => updateFilter('action_status', value)}
          options={[['', 'All'], ...actionOptions]}
        />
        <Select
          label="Result"
          value={filters.result_status}
          onChange={(value) => updateFilter('result_status', value)}
          options={[['', 'All'], ...resultOptions]}
        />
        <Select
          label="Run"
          value={filters.run_id}
          onChange={(value) => updateFilter('run_id', value)}
          options={[['', 'All Runs'], ...runs.map((run) => [run.id, formatDateTime(run.started_at)])]}
        />
        <Select
          label="URL Type"
          value={filters.url_type}
          onChange={(value) => updateFilter('url_type', value)}
          options={[
            ['', 'Any'],
            ['final', 'Final'],
            ['source', 'Source'],
            ['provider', 'Provider'],
          ]}
        />
        <TextFilter
          label="Company"
          icon={<Search size={15} />}
          value={filters.company}
          onChange={(value) => updateFilter('company', value)}
        />
        <TextFilter
          label="Location"
          icon={<MapPin size={15} />}
          value={filters.location}
          onChange={(value) => updateFilter('location', value)}
        />
        <NumberFilter
          label="Min DeepSeek"
          value={filters.min_deepseek_score}
          onChange={(value) => updateFilter('min_deepseek_score', value)}
        />
        <NumberFilter
          label="Min Embedding"
          value={filters.min_embedding_score}
          onChange={(value) => updateFilter('min_embedding_score', value)}
        />
      </div>
      <div className="mt-3 flex flex-wrap gap-3 text-sm">
        <label className="inline-flex items-center gap-2">
          <input
            type="checkbox"
            checked={filters.include_archived}
            onChange={(event) => updateFilter('include_archived', event.target.checked)}
          />
          Show archived outcomes
        </label>
        <Select
          label="Salary"
          value={filters.has_salary}
          onChange={(value) => updateFilter('has_salary', value)}
          options={[
            ['', 'Any salary'],
            ['true', 'Has salary'],
            ['false', 'No salary'],
          ]}
          compact
        />
      </div>
    </section>
  );
}

function Select({ label, value, onChange, options, disabled = false, compact = false }) {
  return (
    <label className={compact ? 'inline-flex items-center gap-2' : 'grid gap-1 text-sm'}>
      <span className="text-xs font-medium uppercase text-zinc-500">{label}</span>
      <select
        disabled={disabled}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="min-h-9 rounded-md border border-zinc-300 bg-white px-2 py-1 text-sm disabled:bg-zinc-100"
      >
        {options.map(([optionValue, optionLabel]) => (
          <option key={optionValue} value={optionValue}>
            {optionLabel}
          </option>
        ))}
      </select>
    </label>
  );
}

function TextFilter({ label, icon, value, onChange }) {
  return (
    <label className="grid gap-1 text-sm">
      <span className="text-xs font-medium uppercase text-zinc-500">{label}</span>
      <span className="flex min-h-9 items-center gap-2 rounded-md border border-zinc-300 bg-white px-2">
        {icon}
        <input
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className="w-full border-0 bg-transparent py-1 outline-none"
        />
      </span>
    </label>
  );
}

function NumberFilter({ label, value, onChange }) {
  return (
    <label className="grid gap-1 text-sm">
      <span className="text-xs font-medium uppercase text-zinc-500">{label}</span>
      <input
        type="number"
        min="0"
        max="100"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="min-h-9 rounded-md border border-zinc-300 bg-white px-2 py-1 text-sm"
      />
    </label>
  );
}

function JobCard({ job, patchJob }) {
  const [saving, setSaving] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const salaryText = salary(job);
  const age = statusAge(job);

  async function update(patch) {
    setSaving(true);
    try {
      await patchJob(job.id, patch);
    } finally {
      setSaving(false);
    }
  }

  return (
    <article className="rounded-md border border-zinc-200 bg-white p-4 shadow-sm">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="break-words text-lg font-semibold text-zinc-950">{job.title}</h2>
            {job.deepseek_tier ? (
              <span className={`rounded-full border px-2 py-0.5 text-xs ${badgeClass(job.deepseek_tier)}`}>
                {job.deepseek_tier.replaceAll('_', ' ')}
              </span>
            ) : null}
            {job.deepseek_action ? (
              <span className={`rounded-full border px-2 py-0.5 text-xs ${badgeClass(job.deepseek_action)}`}>
                {job.deepseek_action}
              </span>
            ) : null}
          </div>
          <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm text-zinc-600">
            <span className="inline-flex items-center gap-1">
              <Briefcase size={14} />
              {job.company}
            </span>
            <span className="inline-flex items-center gap-1">
              <MapPin size={14} />
              {job.location || 'Unknown'}
            </span>
            <span className="inline-flex items-center gap-1">
              <CalendarDays size={14} />
              {formatDate(job.posted_date)}
            </span>
            {age ? (
              <span
                className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs ${
                  age.tone === 'warn'
                    ? 'border-amber-200 bg-amber-50 text-amber-800'
                    : 'border-zinc-200 bg-zinc-50 text-zinc-600'
                }`}
              >
                {age.label}
              </span>
            ) : null}
            {salaryText ? <span>{salaryText}</span> : null}
          </div>
          {job.salary_level_hint ? (
            <div className="mt-2 inline-flex items-center gap-2 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-xs text-amber-800">
              <AlertTriangle size={14} />
              {job.salary_level_hint}
            </div>
          ) : null}
          {job.min_years_required != null ? (
            <div className="mt-2 inline-flex items-center gap-2 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-xs text-amber-800">
              <AlertTriangle size={14} />
              Requires {job.min_years_required}+ years
            </div>
          ) : null}
          <p className="mt-3 text-sm leading-6 text-zinc-700">{job.description_excerpt}</p>
        </div>

        <div className="grid gap-2 text-sm lg:w-60">
          <a
            href={job.selected_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex min-h-10 items-center justify-center gap-2 rounded-md bg-zinc-950 px-3 py-2 text-white"
          >
            <ExternalLink size={16} />
            Open {job.selected_url_type}
          </a>
          <div className="flex items-center gap-2 text-xs text-zinc-500">
            <LinkIcon size={14} />
            {job.source_name}
          </div>
          <Select
            label="Action"
            value={job.action_status}
            onChange={(value) => update({ action_status: value })}
            options={actionOptions}
          />
          <Select
            label="Result"
            value={job.result_status}
            onChange={(value) => update({ result_status: value })}
            options={resultOptions}
          />
          {saving ? <span className="text-xs text-zinc-500">Saving...</span> : null}
        </div>
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-3">
        <Score label="Embedding" value={job.embedding_score} />
        <Score label="DeepSeek" value={job.deepseek_score} />
        <Score label="Confidence" value={job.deepseek_confidence || 'n/a'} />
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-3">
        <ReasonList title="Why" items={job.why} />
        <ReasonList title="Watchouts" items={job.watchouts} />
        <ReasonList title="Missing Evidence" items={job.missing_evidence} />
      </div>

      <div className="mt-4">
        <button
          type="button"
          onClick={() => setExpanded((current) => !current)}
          className="text-sm font-medium text-zinc-700 underline"
        >
          {expanded ? 'Hide notes' : 'Edit notes'}
        </button>
        {expanded ? (
          <NotesEditor notes={job.notes || ''} onSave={(notes) => update({ notes })} />
        ) : null}
      </div>
    </article>
  );
}

function NotesEditor({ notes, onSave }) {
  const [draft, setDraft] = useState(notes);

  useEffect(() => {
    setDraft(notes);
  }, [notes]);

  return (
    <div className="mt-2 grid gap-2">
      <textarea
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        rows={3}
        className="w-full rounded-md border border-zinc-300 p-2 text-sm"
      />
      <button
        type="button"
        onClick={() => onSave(draft)}
        className="justify-self-start rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-sm text-zinc-800"
      >
        Save notes
      </button>
    </div>
  );
}

function Score({ label, value }) {
  return (
    <div className="rounded-md border border-zinc-200 bg-zinc-50 px-3 py-2">
      <div className="text-xs font-medium uppercase text-zinc-500">{label}</div>
      <div className="mt-1 text-lg font-semibold text-zinc-950">{value ?? 'n/a'}</div>
    </div>
  );
}

function ReasonList({ title, items }) {
  return (
    <div className="rounded-md border border-zinc-200 p-3">
      <div className="text-xs font-medium uppercase text-zinc-500">{title}</div>
      {items?.length ? (
        <ul className="mt-2 list-disc space-y-1 pl-4 text-sm text-zinc-700">
          {items.map((item, index) => (
            <li key={`${title}-${index}`}>{item}</li>
          ))}
        </ul>
      ) : (
        <div className="mt-2 text-sm text-zinc-500">No notes</div>
      )}
    </div>
  );
}

function RunsView({ runs, openRun }) {
  return (
    <section className="grid gap-3">
      {runs.length === 0 ? (
        <div className="rounded-md border border-zinc-200 bg-white p-5 text-zinc-600">No scrape runs saved yet.</div>
      ) : null}
      {runs.map((run) => (
        <article key={run.id} className="rounded-md border border-zinc-200 bg-white p-4">
          <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
            <div>
              <h2 className="font-semibold text-zinc-950">{formatDateTime(run.started_at)}</h2>
              <p className="mt-1 text-sm text-zinc-600">
                Requested {run.jobs_requested}, provider returned {run.provider_records}, survived filters{' '}
                {run.filtered_jobs_count}
              </p>
              <div className="mt-2 flex flex-wrap gap-2 text-xs text-zinc-600">
                <span className="rounded-full border border-zinc-200 px-2 py-1">URL {run.url_mode}</span>
                <span className="rounded-full border border-zinc-200 px-2 py-1">Company {run.company_mode}</span>
                <span className="rounded-full border border-zinc-200 px-2 py-1">
                  Freshness {run.freshness_days || 'n/a'}d
                </span>
                {run.include_seen ? (
                  <span className="rounded-full border border-zinc-200 px-2 py-1">Included seen</span>
                ) : null}
              </div>
              {run.error_message ? <p className="mt-2 text-sm text-red-700">{run.error_message}</p> : null}
            </div>
            <button
              type="button"
              onClick={() => openRun(run.id)}
              className="inline-flex min-h-10 items-center justify-center rounded-md bg-zinc-950 px-3 py-2 text-sm text-white"
            >
              Open jobs
            </button>
          </div>
        </article>
      ))}
    </section>
  );
}

export default App;
