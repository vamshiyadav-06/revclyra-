import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  Building2,
  CheckCircle2,
  ChevronRight,
  RefreshCw,
} from 'lucide-react';
import {
  apiAdminListIndividualUsers,
  apiAdminListLoginLockouts,
  apiAdminListOrganisations,
  apiGetDocuments,
} from '../../services/api';
import type { DocumentCounts } from '../../types';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import { onAdminDataChanged } from '../../components/admin/shell/adminEvents';
import { useRefreshSpinner } from '../../components/ui/useRefreshSpinner';
import { ORG_STATUS_LABELS } from '../../components/organisation/orgFormat';
import { ORG_STATUS_ORDER, buildAttentionItems, countOrganisations, type OrganisationCounts } from './adminStats';

type Source<T> = { status: 'loading' } | { status: 'ready'; data: T } | { status: 'error'; message: string };

interface OverviewData {
  organisations: Source<OrganisationCounts>;
  users: Source<number>;
  documents: Source<DocumentCounts>;
  lockouts: Source<number>;
}

const LOADING: OverviewData = {
  organisations: { status: 'loading' },
  users: { status: 'loading' },
  documents: { status: 'loading' },
  lockouts: { status: 'loading' },
};

function settle<T>(result: PromiseSettledResult<T>, fallback: string): Source<T> {
  if (result.status === 'fulfilled') return { status: 'ready', data: result.value };
  return { status: 'error', message: result.reason instanceof Error ? result.reason.message : fallback };
}

const ready = <T,>(source: Source<T>): T | null => (source.status === 'ready' ? source.data : null);

/** Super Admin Dashboard: live platform figures from existing endpoints only. Nothing is hard-coded. */
export function AdminOverviewPage() {
  const [data, setData] = useState<OverviewData>(LOADING);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const spinner = useRefreshSpinner();
  const mounted = useRef(true);

  const load = useCallback(async () => {
    const [organisations, users, documents, lockouts] = await Promise.allSettled([
      apiAdminListOrganisations().then(countOrganisations),
      apiAdminListIndividualUsers({ limit: 1 }).then((response) => response.total),
      apiGetDocuments({ page: 1, page_size: 1 }).then((response) => response.counts),
      apiAdminListLoginLockouts().then((response) => response.users.length),
    ]);
    if (!mounted.current) return;
    setData({
      organisations: settle(organisations, 'Could not load organisations.'),
      users: settle(users, 'Could not load users.'),
      documents: settle(documents, 'Could not load documents.'),
      lockouts: settle(lockouts, 'Could not load locked accounts.'),
    });
    setUpdatedAt(new Date());
  }, []);

  useEffect(() => {
    mounted.current = true;
    void load();
    const unsubscribe = onAdminDataChanged(() => void load());
    const onFocus = () => void load();
    window.addEventListener('focus', onFocus);
    return () => {
      mounted.current = false;
      unsubscribe();
      window.removeEventListener('focus', onFocus);
    };
  }, [load]);

  const orgCounts = ready(data.organisations);
  const docCounts = ready(data.documents);
  const userTotal = ready(data.users);
  const lockedTotal = ready(data.lockouts);
  const anyLoading = Object.values(data).some((source) => source.status === 'loading');
  const failures = Object.values(data).filter((source): source is { status: 'error'; message: string } => source.status === 'error');

  const attention = buildAttentionItems({
    requestedOrganisations: orgCounts?.requested,
    lockedAccounts: lockedTotal,
    failedDocuments: docCounts?.failed,
    pendingDocuments: docCounts?.pending,
  });

  return (
    <div className="adm-stack">
      <section className="adm-card" aria-labelledby="admin-overview-title">
        <AdminCardHeader
          title="Platform overview"
          titleId="admin-overview-title"
          description={
            updatedAt
              ? `Live figures from the platform. Updated ${updatedAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.`
              : 'Live figures from the platform.'
          }
          actions={
            <button
              type="button"
              className="adm-btn"
              disabled={spinner.spinning}
              aria-busy={spinner.spinning}
              onClick={() => {
                spinner.start();
                void load().finally(spinner.stop);
              }}
            >
              <RefreshCw size={16} aria-hidden="true" className={spinner.spinning ? 'animate-spin' : ''} /> Refresh
            </button>
          }
        />

        {failures.length > 0 && (
          <p className="org-alert" role="alert">
            <AlertTriangle size={16} aria-hidden="true" />
            <span>Some figures could not be loaded: {failures.map((failure) => failure.message).join(' ')}</span>
          </p>
        )}

        <div className="adm-tiles">
          <AdminTile
            label="Organisations"
            tone="brand"
            value={orgCounts?.total ?? null}
            loading={data.organisations.status === 'loading'}
            error={data.organisations.status === 'error'}
            hint={orgCounts ? `${orgCounts.active} active · ${orgCounts.requested} awaiting approval` : undefined}
          />
          <AdminTile
            label="Individual users"
            tone="violet"
            value={userTotal}
            loading={data.users.status === 'loading'}
            error={data.users.status === 'error'}
            hint="Accounts outside organisations"
          />
          <AdminTile
            label="Documents"
            tone="success"
            value={docCounts?.all ?? null}
            loading={data.documents.status === 'loading'}
            error={data.documents.status === 'error'}
            hint={docCounts ? `${docCounts.completed} indexed · ${docCounts.failed} failed` : undefined}
          />
          <AdminTile
            label="Knowledge chunks"
            tone="warn"
            value={docCounts?.total_chunks ?? null}
            loading={data.documents.status === 'loading'}
            error={data.documents.status === 'error'}
            hint="Searchable passages"
          />
          <AdminTile
            label="Locked accounts"
            tone={lockedTotal ? 'danger' : 'neutral'}
            value={lockedTotal}
            loading={data.lockouts.status === 'loading'}
            error={data.lockouts.status === 'error'}
            hint={lockedTotal ? 'Need a one-time key' : 'No accounts locked'}
          />
        </div>
      </section>

      <div className="adm-grid-2">
        <section className="adm-card" aria-labelledby="admin-attention-title">
          <h2 id="admin-attention-title" className="adm-section-title">
            Needs attention
          </h2>
          {anyLoading && attention.length === 0 ? (
            <div className="adm-skeleton-list" aria-label="Loading">
              <span className="adm-skeleton" />
              <span className="adm-skeleton" />
            </div>
          ) : attention.length > 0 ? (
            <ul className="adm-notice-list adm-notice-list-card">
              {attention.map((item) => (
                <li key={item.id}>
                  <Link to={item.to} className="adm-notice-item">
                    <span className={`adm-dot adm-dot-${item.tone}`} aria-hidden="true" />
                    <span className="adm-notice-text">{item.text}</span>
                    <ChevronRight size={16} aria-hidden="true" />
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <div className="adm-state">
              <span className="adm-state-icon adm-state-icon-success" aria-hidden="true">
                <CheckCircle2 size={22} />
              </span>
              <strong>Nothing needs your attention</strong>
              <span>
                {failures.length > 0
                  ? 'Based on the figures that could be loaded.'
                  : 'No organisation requests, locked accounts or failed documents.'}
              </span>
            </div>
          )}
        </section>

        <section className="adm-card" aria-labelledby="admin-org-status-title">
          <h2 id="admin-org-status-title" className="adm-section-title">
            Organisations by status
          </h2>
          {data.organisations.status === 'loading' ? (
            <div className="adm-skeleton-list" aria-label="Loading">
              <span className="adm-skeleton" />
              <span className="adm-skeleton" />
              <span className="adm-skeleton" />
            </div>
          ) : !orgCounts ? (
            <div className="adm-state adm-state-error">
              <span className="adm-state-icon" aria-hidden="true">
                <AlertTriangle size={22} />
              </span>
              <strong>Organisation figures are unavailable</strong>
              <span>Use Refresh to try again.</span>
            </div>
          ) : orgCounts.total === 0 ? (
            <div className="adm-state">
              <span className="adm-state-icon" aria-hidden="true">
                <Building2 size={22} />
              </span>
              <strong>No organisations yet</strong>
              <span>Organisations you create or approve appear here.</span>
            </div>
          ) : (
            <ul className="adm-status-bars">
              {ORG_STATUS_ORDER.map((status) => {
                const count = orgCounts[status];
                const share = orgCounts.total ? Math.round((count / orgCounts.total) * 100) : 0;
                return (
                  <li key={status}>
                    <Link to={`/admin/organisations?status=${status}`} className="adm-status-row">
                      <span className="adm-status-name">{ORG_STATUS_LABELS[status]}</span>
                      <span className="adm-status-track" aria-hidden="true">
                        <span className={`adm-status-fill adm-fill-${status}`} style={{ width: `${share}%` }} />
                      </span>
                      <span className="adm-status-count">{count.toLocaleString()}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
