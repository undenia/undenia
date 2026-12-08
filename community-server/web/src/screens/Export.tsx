// SPDX-License-Identifier: Apache-2.0
import { Card, CodeBlock, Select, buttonClassName } from '@undenia/ui';
import { useState } from 'react';
import type { Sensor } from '../api';
import { useAppT } from '../i18n';
import { useResource } from './common';

export function ExportScreen() {
  const t = useAppT();
  const sensors = useResource<Sensor[]>('/v1/sensors');
  const [sensor, setSensor] = useState('');
  const exportHref = sensor ? `/v1/export?sensor=${encodeURIComponent(sensor)}` : '/v1/export';

  return (
    <>
      <h1>{t('app.export.title')}</h1>
      <p>{t('app.export.intro')}</p>
      <Card title={t('app.export.download')}>
        <div className="stack">
          <Select
            label={t('app.export.scope')}
            name="sensor"
            value={sensor}
            onChange={(e) => setSensor(e.target.value)}
            options={[
              { value: '', label: t('app.export.allSensors') },
              ...(sensors.data ?? []).map((s) => ({ value: s.id, label: s.name || s.id })),
            ]}
          />
          <div className="row">
            <a className={buttonClassName('primary')} href={exportHref} download="undenia-export.jsonl">
              {t('app.export.events')}
            </a>
            <a className={buttonClassName('secondary')} href="/v1/export/keys" download="keys.json">
              {t('app.export.keys')}
            </a>
            <a className={buttonClassName('secondary')} href="/v1/export/anchors" download="anchors.jsonl">
              {t('app.export.anchors')}
            </a>
          </div>
        </div>
      </Card>
      <Card title={t('app.export.verifyTitle')}>
        <div className="stack">
          <p>{t('app.export.verifyIntro')}</p>
          <CodeBlock code="undenia-verify --keys keys.json undenia-export.jsonl" language="shell" />
          <p className="muted">{t('app.export.verifyNote')}</p>
        </div>
      </Card>
    </>
  );
}
