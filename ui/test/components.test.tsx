// SPDX-License-Identifier: Apache-2.0
import { act, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import {
  AgentCard,
  Badge,
  Button,
  Card,
  ChainStatus,
  countBestEffort,
  isBestEffortEvent,
  PartialCaptureBadge,
  CodeBlock,
  Dialog,
  EmptyState,
  EventTimeline,
  Input,
  LanguageSwitcher,
  Select,
  Status,
  Table,
  Tabs,
  ThemeSwitcher,
  useToast,
  type Locale,
  type TableColumn,
  type UndeniaEvent,
} from '../src';
import { sampleEvents } from './fixtures';
import { axeViolations, renderWithIntl } from './utils';

describe('Button', () => {
  it('is a non-submitting button by default and announces loading', async () => {
    const { container } = renderWithIntl(
      <Button variant="primary" loading>
        Save
      </Button>,
    );
    const button = screen.getByRole('button', { name: /Loading….*Save/ });
    expect(button).toHaveAttribute('type', 'button');
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('aria-busy', 'true');
    expect(await axeViolations(container)).toEqual([]);
  });

  it('calls onClick', async () => {
    const onClick = vi.fn();
    renderWithIntl(<Button onClick={onClick}>Go</Button>);
    await userEvent.click(screen.getByRole('button', { name: 'Go' }));
    expect(onClick).toHaveBeenCalledOnce();
  });
});

describe('Input and Select', () => {
  it('links label, hint and error', async () => {
    const { container } = renderWithIntl(
      <>
        <Input label="Organization" hint="Shown to your team" error="Too long" required />
        <Select label="Retention" options={[{ value: '30', label: '30 days' }]} />
      </>,
    );
    const input = screen.getByRole('textbox', { name: /Organization/ });
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(input).toHaveAccessibleDescription('Shown to your team Error: Too long');
    expect(screen.getByRole('combobox', { name: 'Retention' })).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });
});

describe('Badge, Status, Card, EmptyState', () => {
  it('render accessible content', async () => {
    const { container } = renderWithIntl(
      <main>
        <Card title="Sensors" eyebrow="Fleet" actions={<Badge tone="success">ok</Badge>}>
          <Status tone="danger" label="Silent" />
        </Card>
        <EmptyState title="No agents yet" description="Install a sensor." action={<Button>Add</Button>} />
      </main>,
    );
    expect(screen.getByRole('region', { name: 'Sensors' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'No agents yet' })).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });
});

describe('Dialog', () => {
  function Harness() {
    const [open, setOpen] = useState(false);
    return (
      <>
        <Button onClick={() => setOpen(true)}>Open</Button>
        <Dialog
          open={open}
          onClose={() => setOpen(false)}
          title="Stop agent"
          description="The agent will be stopped."
          role="alertdialog"
          footer={
            <>
              <Button onClick={() => setOpen(false)}>Cancel</Button>
              <Button variant="danger">Stop</Button>
            </>
          }
        />
      </>
    );
  }

  it('moves focus in, traps it, closes on Escape and restores focus', async () => {
    const user = userEvent.setup();
    renderWithIntl(<Harness />);
    const opener = screen.getByRole('button', { name: 'Open' });
    await user.click(opener);
    const dialog = screen.getByRole('alertdialog', { name: 'Stop agent' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription('The agent will be stopped.');
    expect(within(dialog).getByRole('button', { name: 'Close' })).toHaveFocus();
    expect(await axeViolations(document.body)).toEqual([]);

    await user.tab();
    await user.tab();
    expect(within(dialog).getByRole('button', { name: 'Stop' })).toHaveFocus();
    await user.tab();
    expect(within(dialog).getByRole('button', { name: 'Close' })).toHaveFocus();
    await user.tab({ shift: true });
    expect(within(dialog).getByRole('button', { name: 'Stop' })).toHaveFocus();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });
});

describe('Toast', () => {
  function Trigger({ tone }: { tone: 'info' | 'danger' }) {
    const { show } = useToast();
    return <Button onClick={() => show({ title: `Saved ${tone}`, tone })}>Notify {tone}</Button>;
  }

  it('announces politely, errors assertively, and can be dismissed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const { container } = renderWithIntl(
      <>
        <Trigger tone="info" />
        <Trigger tone="danger" />
      </>,
    );
    await user.click(screen.getByRole('button', { name: 'Notify info' }));
    await user.click(screen.getByRole('button', { name: 'Notify danger' }));
    expect(within(screen.getByRole('status')).getByText('Saved info')).toBeInTheDocument();
    expect(within(screen.getByRole('alert')).getByText('Saved danger')).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);

    act(() => {
      vi.advanceTimersByTime(7000);
    });
    expect(screen.queryByText('Saved info')).not.toBeInTheDocument();
    // Errors stay until dismissed.
    expect(screen.getByText('Saved danger')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText('Saved danger')).not.toBeInTheDocument();
    vi.useRealTimers();
  });

  it('throws outside the provider', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    function Orphan() {
      useToast();
      return null;
    }
    expect(() => renderWithIntl(<Orphan />, 'en', { wrapper: undefined })).toThrow(/ToastProvider/);
    spy.mockRestore();
  });
});

describe('Tabs', () => {
  it('supports arrow keys, Home and End', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(
      <Tabs
        label="Session views"
        items={[
          { id: 'timeline', label: 'Timeline', content: <p>Timeline panel</p> },
          { id: 'files', label: 'Files', content: <p>Files panel</p> },
          { id: 'network', label: 'Network', content: <p>Network panel</p> },
        ]}
      />,
    );
    const first = screen.getByRole('tab', { name: 'Timeline' });
    expect(first).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel')).toHaveTextContent('Timeline panel');
    await user.click(first);
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Files' })).toHaveFocus();
    expect(screen.getByRole('tabpanel')).toHaveTextContent('Files panel');
    await user.keyboard('{End}');
    expect(screen.getByRole('tab', { name: 'Network' })).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowRight}');
    expect(first).toHaveFocus();
    await user.keyboard('{ArrowLeft}{Home}');
    expect(first).toHaveAttribute('aria-selected', 'true');
    expect(await axeViolations(container)).toEqual([]);
  });
});

interface Row {
  id: string;
  name: string;
  events: number;
}

const columns: TableColumn<Row>[] = [
  { id: 'name', header: 'Agent', cell: (r) => r.name, sortValue: (r) => r.name, rowHeader: true },
  { id: 'events', header: 'Events', cell: (r) => r.events, sortValue: (r) => r.events, align: 'end' },
];
const rows: Row[] = Array.from({ length: 12 }, (_, i) => ({ id: `a${i}`, name: `agent-${i}`, events: (i * 7) % 5 }));

describe('Table', () => {
  it('sorts with aria-sort and paginates', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(
      <Table caption="Agents" columns={columns} rows={rows} getRowId={(r) => r.id} pageSize={5} />,
    );
    expect(screen.getAllByRole('row')).toHaveLength(6);
    expect(screen.getByText('1–5 of 12')).toBeInTheDocument();

    const header = screen.getByRole('columnheader', { name: 'Agent' });
    expect(header).toHaveAttribute('aria-sort', 'none');
    await user.click(within(header).getByRole('button'));
    expect(header).toHaveAttribute('aria-sort', 'ascending');
    // Numeric collation: agent-2 comes before agent-10.
    expect(screen.getAllByRole('rowheader').map((c) => c.textContent)).toEqual([
      'agent-0',
      'agent-1',
      'agent-2',
      'agent-3',
      'agent-4',
    ]);
    await user.click(within(header).getByRole('button'));
    expect(header).toHaveAttribute('aria-sort', 'descending');
    expect(screen.getAllByRole('rowheader')[0]).toHaveTextContent('agent-11');

    const pagination = screen.getByRole('navigation', { name: 'Pagination' });
    expect(within(pagination).getByRole('button', { name: 'Previous page' })).toBeDisabled();
    await user.click(within(pagination).getByRole('button', { name: 'Next page' }));
    await user.click(within(pagination).getByRole('button', { name: 'Next page' }));
    expect(screen.getByText('11–12 of 12')).toBeInTheDocument();
    expect(within(pagination).getByRole('button', { name: 'Next page' })).toBeDisabled();
    expect(await axeViolations(container)).toEqual([]);
  });

  it('shows an empty message', () => {
    renderWithIntl(<Table caption="Agents" columns={columns} rows={[]} getRowId={(r) => r.id} />, 'fr');
    expect(screen.getByText('Aucune donnée à afficher.')).toBeInTheDocument();
  });

  it('formats numbers per locale', () => {
    const many = Array.from({ length: 1500 }, (_, i) => ({ id: `r${i}`, name: `n${i}`, events: i }));
    renderWithIntl(
      <Table caption="Agents" columns={columns} rows={many} getRowId={(r) => r.id} pageSize={1000} />,
      'fr',
    );
    expect(screen.getByText(/1–1\s000 sur 1\s500/)).toBeInTheDocument();
  });
});

describe('CodeBlock', () => {
  it('copies and announces the result', async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    const { container } = renderWithIntl(
      <CodeBlock code="undenia verify evidence.undenia" language="bash" label="Verify command" />,
    );
    await user.click(screen.getByRole('button', { name: 'Copy code to clipboard' }));
    expect(writeText).toHaveBeenCalledWith('undenia verify evidence.undenia');
    expect(await screen.findByText('Copied to clipboard')).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });

  it('reports a failed copy', async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
    renderWithIntl(<CodeBlock code="x" />, 'es');
    await user.click(screen.getByRole('button', { name: 'Copiar el código al portapapeles' }));
    expect(await screen.findByText(/No se pudo copiar/)).toBeInTheDocument();
  });
});

describe('EventTimeline', () => {
  it('renders every event kind as text, in order', async () => {
    const { container } = renderWithIntl(<EventTimeline events={sampleEvents} highlightSeqs={[1]} />);
    const list = screen.getByRole('list', { name: 'Event timeline' });
    const items = within(list).getAllByRole('listitem');
    expect(items).toHaveLength(sampleEvents.length);
    expect(items[1]).toHaveAttribute('aria-current', 'true');
    expect(screen.getByText("rm -rf '/var/log/agent run.log'")).toBeInTheDocument();
    expect(screen.getByText('Process 4242 exited with code 1')).toBeInTheDocument();
    expect(screen.getByText('[2001:db8::1]:443 (tcp)')).toBeInTheDocument();
    expect(screen.getByText('anthropic · claude-opus · 1,234 tokens in, 0 tokens out')).toBeInTheDocument();
    expect(screen.getByText('Denied by alice@example.com: drop database prod')).toBeInTheDocument();
    expect(screen.getByText('Sequence 10 to 12 lost: buffer overflow')).toBeInTheDocument();
    expect(screen.getByText(/CPU 12.34%/)).toBeInTheDocument();
    expect(screen.getByText('Other event (vendor.custom)')).toBeInTheDocument();
    expect(container.querySelector('time')).toHaveAttribute('datetime', '2026-12-08T16:21:00.123456789Z');
    expect(await axeViolations(container)).toEqual([]);
  });

  it('never interprets event data as HTML', () => {
    const first = sampleEvents[0] as UndeniaEvent;
    const hostile = { ...first, kind: 'file.write', data: { path: '<img src=x onerror=alert(1)>' } };
    const { container } = renderWithIntl(<EventTimeline events={[hostile]} />);
    expect(container.querySelector('img')).toBeNull();
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
  });

  it('is translated', () => {
    renderWithIntl(<EventTimeline events={sampleEvents.slice(0, 3)} />, 'fr');
    expect(screen.getByRole('list', { name: 'Chronologie des événements' })).toBeInTheDocument();
    expect(screen.getByText('Le processus 4242 s’est terminé avec le code 1'.replace('’', "'"))).toBeInTheDocument();
  });

  it('shows an empty state', () => {
    renderWithIntl(<EventTimeline events={[]} />, 'es');
    expect(screen.getByText('Todavía no se ha registrado ningún evento.')).toBeInTheDocument();
  });
});

describe('ChainStatus', () => {
  it.each([
    ['verified', 'Verified'],
    ['incomplete', 'Incomplete'],
    ['tampered', 'Tampered'],
  ] as const)('%s is spelled out', async (status, label) => {
    const { container } = renderWithIntl(
      <ChainStatus
        status={status}
        summary={{
          events: 42,
          firstSeq: 0,
          lastSeq: 41,
          lastSignedSeq: 40,
          gaps: 1,
          unsignedTail: 1,
          firstFailureSeq: 7,
        }}
      />,
    );
    expect(screen.getByRole('heading', { name: label })).toBeInTheDocument();
    expect(screen.getByText('42 events')).toBeInTheDocument();
    expect(screen.getByText('1 unsigned event at the end')).toBeInTheDocument();
    expect(screen.getByText('First failure at sequence 7')).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });

  it('has a compact badge form, translated', () => {
    renderWithIntl(<ChainStatus status="tampered" compact />, 'fr');
    expect(screen.getByText('Falsifié')).toBeInTheDocument();
  });
});

describe('PartialCaptureBadge', () => {
  it.each([
    ['en', 'Partial capture', '4 events'],
    ['fr', 'Capture partielle', '4 événements'],
    ['es', 'Captura parcial', '4 eventos'],
  ] as const)('is spelled out and explained (%s)', async (locale, label, count) => {
    const { container } = renderWithIntl(<PartialCaptureBadge events={4} detailed />, locale);
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getByText(count)).toBeInTheDocument();
    expect(container.querySelector('.ud-capture__description')?.textContent).toMatch(/Endpoint Security/);
    expect(await axeViolations(container)).toEqual([]);
  });

  it('marks best-effort events in the timeline and in the chain status', async () => {
    const first = sampleEvents[0] as UndeniaEvent;
    const partial = { ...first, kind: 'file.write', data: { pid: 1, path: '/a', completeness: 'best_effort' } };
    const complete = { ...first, seq: 1, kind: 'file.write', data: { pid: 1, path: '/b', completeness: 'exhaustive' } };
    const plain = { ...first, seq: 2, kind: 'file.write', data: { pid: 1, path: '/c' } };
    expect([partial, complete, plain].map((e) => isBestEffortEvent(e))).toEqual([true, false, false]);
    expect(isBestEffortEvent({ data: { completeness: 'sampled' } })).toBe(true);
    expect(isBestEffortEvent({ data: null as unknown as Record<string, unknown> })).toBe(false);
    expect(countBestEffort([partial, complete, plain])).toBe(1);
    const { container } = renderWithIntl(<EventTimeline events={[partial, complete, plain]} />);
    expect(screen.getAllByText('Partial capture')).toHaveLength(1);
    expect(await axeViolations(container)).toEqual([]);

    renderWithIntl(<ChainStatus status="verified" summary={{ events: 3, bestEffortEvents: 1 }} />);
    expect(screen.getByRole('heading', { name: 'Verified' })).toBeInTheDocument();
    expect(screen.getAllByText('Partial capture')).toHaveLength(2);
    renderWithIntl(<ChainStatus status="verified" compact summary={{ bestEffortEvents: 2 }} />, 'fr');
    expect(screen.getByText('Capture partielle')).toBeInTheDocument();
  });
});

describe('AgentCard', () => {
  it('shows status, facts and relative time', async () => {
    const now = new Date('2026-12-08T16:30:00Z');
    const { container } = renderWithIntl(
      <AgentCard
        agent={{ id: 'a1', name: 'claude-code' }}
        kind="Claude Code"
        host="build-runner-07"
        model="claude-opus"
        status="silent"
        lastSeen={new Date('2026-12-08T16:25:00Z')}
        now={now}
        eventsToday={1}
        chain="verified"
        href="/agents/a1"
      />,
    );
    expect(screen.getByRole('link', { name: 'claude-code' })).toHaveAttribute('href', '/agents/a1');
    expect(screen.getByText('Silent sensor')).toBeInTheDocument();
    expect(screen.getByText('5 minutes ago')).toBeInTheDocument();
    expect(screen.getByText('1 event today')).toBeInTheDocument();
    expect(screen.getByText('Verified')).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });

  it('names unnamed agents', () => {
    renderWithIntl(<AgentCard agent={{ id: 'a1', name: '' }} status="idle" eventsToday={0} />, 'es');
    expect(screen.getByRole('heading', { name: 'Agente sin nombre' })).toBeInTheDocument();
    expect(screen.getByText('Ningún evento hoy')).toBeInTheDocument();
  });
});

describe('LanguageSwitcher and ThemeSwitcher', () => {
  it('select variant calls onChange with a supported locale', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn<(l: Locale) => void>();
    const { container } = renderWithIntl(<LanguageSwitcher value="en" onChange={onChange} />);
    const select = screen.getByRole('combobox', { name: 'Language' });
    await user.selectOptions(select, 'fr');
    expect(onChange).toHaveBeenCalledWith('fr');
    expect(screen.getByRole('option', { name: 'Español' })).toHaveAttribute('lang', 'es');
    expect(await axeViolations(container)).toEqual([]);
  });

  it('links variant marks the current language', async () => {
    const { container } = renderWithIntl(
      <LanguageSwitcher variant="links" value="fr" getHref={(l) => `/${l}/`} />,
      'fr',
    );
    const nav = screen.getByRole('navigation', { name: 'Langue' });
    expect(within(nav).getByRole('link', { name: 'Français' })).toHaveAttribute('aria-current', 'true');
    expect(within(nav).getByRole('link', { name: 'English' })).toHaveAttribute('hreflang', 'en');
    expect(await axeViolations(container)).toEqual([]);
  });

  it('theme switcher offers system, dark and light', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    renderWithIntl(<ThemeSwitcher value="system" onChange={onChange} />, 'fr');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Thème' }), 'light');
    expect(onChange).toHaveBeenCalledWith('light');
  });
});
