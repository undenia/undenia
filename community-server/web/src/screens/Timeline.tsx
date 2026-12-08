// SPDX-License-Identifier: Apache-2.0
import { Button, EventTimeline, Input, Select, knownEventKinds, useT } from '@undenia/ui';
import { useEffect, useState, type FormEvent } from 'react';
import { get, type EventPage, type Sensor, type StoredEvent } from '../api';
import { useAppT } from '../i18n';
import { navigate } from '../router';
import { ErrorText, useResource } from './common';

const families = ['process.', 'file.', 'net.', 'llm.', 'mcp.', 'approval.', 'sensor.'];

export function TimelineScreen({ url }: { url: URL }) {
  const t = useAppT();
  const tu = useT();
  const sensors = useResource<Sensor[]>('/v1/sensors');
  const params = url.searchParams;
  const [agent, setAgent] = useState(params.get('agent') ?? '');
  const [sensor, setSensor] = useState(params.get('sensor') ?? '');
  const [kind, setKind] = useState(params.get('kind') ?? '');
  const [items, setItems] = useState<StoredEvent[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);

  const query = url.search;

  const load = async (after: number | null) => {
    const q = new URLSearchParams(query);
    q.set('limit', '100');
    if (after !== null) q.set('cursor', String(after));
    setLoading(true);
    try {
      const page = await get<EventPage>(`/v1/events?${q.toString()}`);
      setItems((prev) => (after === null ? page.items : [...prev, ...page.items]));
      setCursor(page.next_cursor);
      setError(null);
    } catch (e) {
      setError(e);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);

  const apply = (e: FormEvent) => {
    e.preventDefault();
    const q = new URLSearchParams();
    if (agent.trim()) q.set('agent', agent.trim());
    if (sensor) q.set('sensor', sensor);
    if (kind) q.set('kind', kind);
    const s = q.toString();
    navigate(s ? `/timeline?${s}` : '/timeline');
  };

  const kindOptions = [
    { value: '', label: t('app.timeline.allKinds') },
    ...families.map((f) => ({ value: f, label: `${f}*` })),
    ...knownEventKinds.map((k) => ({ value: k, label: k })),
  ];
  const sensorOptions = [
    { value: '', label: t('app.timeline.allSensors') },
    ...(sensors.data ?? []).map((s) => ({ value: s.id, label: s.name || s.id })),
  ];

  return (
    <>
      <h1>{t('app.timeline.title')}</h1>
      <form className="row" onSubmit={apply} aria-label={t('app.timeline.filters')}>
        <Input label={t('app.timeline.agent')} name="agent" value={agent} onChange={(e) => setAgent(e.target.value)} />
        <Select label={t('app.timeline.sensor')} name="sensor" options={sensorOptions} value={sensor} onChange={(e) => setSensor(e.target.value)} />
        <Select label={t('app.timeline.kind')} name="kind" options={kindOptions} value={kind} onChange={(e) => setKind(e.target.value)} />
        <Button type="submit" variant="primary">
          {t('app.timeline.apply')}
        </Button>
      </form>
      <ErrorText error={error} />
      <p className="muted">{t('app.timeline.newestFirst')}</p>
      <EventTimeline
        events={items.map((i) => i.event)}
        label={t('app.timeline.title')}
        showAgent
        emptyMessage={loading ? tu('ui.common.loading') : undefined}
      />
      {cursor !== null && (
        <Button type="button" onClick={() => void load(cursor)} loading={loading}>
          {t('app.timeline.more')}
        </Button>
      )}
    </>
  );
}
