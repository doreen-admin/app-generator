'use client';

import { useCallback, useEffect, useState, type FC } from 'react';
import { useTranslations } from 'next-intl';
import AppBox from '@/components/ui/AppBox';
import AppButton from '@/components/ui/AppButton';
import { AppDialog } from '@/components/ui/AppDialog';
import AppSurface from '@/components/ui/AppSurface';
import AppText from '@/components/ui/AppText';
import AppFieldInput from '@/components/ui/forms/AppFieldInput';
import AppFieldBoolean from '@/components/ui/forms/AppFieldBoolean';
import AppInputAction from '@/components/ui/AppInputAction';
import AppSection from '@/components/ui/layout/AppSection';
import {
  issueApiKey,
  listApiKeys,
  revokeApiKey,
  setApiKeyExpiry,
  updateApiKeyScope,
  type ApiKeyOverview,
  type ApiKeyRefusal,
  type ApiKeyRoleRef,
  type ApiKeySummary,
} from '@/lib/setting/api-key-actions';

// The settings view passes its record and permissions to every entity-level component;
// this panel reads its own state through the Server Actions and needs none of them.
interface ApiKeyPanelProps {
  src?: unknown;
  permissions?: unknown;
  currentUserRoleIds?: string[];
  currentUserId?: string | null;
}

const DAY_MS = 24 * 60 * 60 * 1000;

// `YYYY-MM-DDTHH:mm` in the browser's time zone, the value format of a datetime-local input.
function toLocalInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

// The chosen expiry as an ISO string, or null when it is not a future date-time.
function futureIso(local: string): string | null {
  const date = new Date(local);
  return Number.isNaN(date.getTime()) || date.getTime() <= Date.now() ? null : date.toISOString();
}

const formatDate = (iso: string) => new Date(iso).toLocaleString();

type Scope = { restricted: boolean; roleIds: string[] };
type Expiry = { never: boolean; local: string };

/** Expiry input: a date-time, or "never expires". */
const ExpiryInput: FC<{ label: string; value: Expiry; onChange: (v: Expiry) => void; testId: string }> = ({
  label,
  value,
  onChange,
  testId,
}) => {
  const t = useTranslations('ApiKey');
  return (
    <AppBox display="flex" alignItems="center" gap={2} mt={1} mb={1}>
      {!value.never && (
        <AppFieldInput
          label={label}
          type="datetime-local"
          value={value.local}
          onChange={(local) => onChange({ ...value, local })}
          testId={testId}
        />
      )}
      <AppFieldBoolean
        label={t('neverExpiresOption')}
        checked={value.never}
        onChange={(e) => onChange({ ...value, never: e.target.checked })}
      />
    </AppBox>
  );
};

/** Scope input: every permission of the account, or only the ticked roles. */
const ScopeInput: FC<{ roleOptions: ApiKeyRoleRef[]; value: Scope; onChange: (v: Scope) => void }> = ({
  roleOptions,
  value,
  onChange,
}) => {
  const t = useTranslations('ApiKey');
  const toggle = (id: string, on: boolean) =>
    onChange({ ...value, roleIds: on ? [...value.roleIds, id] : value.roleIds.filter((r) => r !== id) });
  return (
    <AppBox mt={1} mb={1}>
      <AppFieldBoolean
        label={t('restrictOption')}
        checked={value.restricted}
        onChange={(e) => onChange({ restricted: e.target.checked, roleIds: e.target.checked ? value.roleIds : [] })}
      />
      {value.restricted && (
        <AppBox display="flex" gap={1} className="flex-wrap pl-6">
          {roleOptions.map((role) => (
            <AppFieldBoolean
              key={role.id}
              label={role.name}
              checked={value.roleIds.includes(role.id)}
              onChange={(e) => toggle(role.id, e.target.checked)}
            />
          ))}
        </AppBox>
      )}
      {!value.restricted && <AppText>{t('allPermissionsHelp')}</AppText>}
    </AppBox>
  );
};

/** Validates a scope before sending it; returns the refusal the server would give. */
function scopeRefusal(scope: Scope): ApiKeyRefusal | null {
  return scope.restricted && scope.roleIds.length === 0 ? 'rolesRequired' : null;
}

/** One issued key: what it is, what it may do, and its actions. */
const ApiKeyRow: FC<{
  apiKey: ApiKeySummary;
  roleOptions: ApiKeyRoleRef[];
  onChanged: (key: ApiKeySummary) => void;
  onRevoked: (id: string) => void;
}> = ({ apiKey, roleOptions, onChanged, onRevoked }) => {
  const t = useTranslations('ApiKey');
  const [editing, setEditing] = useState<'scope' | 'expiry' | null>(null);
  const [scope, setScope] = useState<Scope>({ restricted: apiKey.restricted, roleIds: apiKey.roles.map((r) => r.id) });
  // Lazy initializer: the "one day from now" default for a key without expiry is read once, on mount.
  const [expiry, setExpiry] = useState<Expiry>(() => ({
    never: apiKey.expiresAt === null,
    local: toLocalInput(apiKey.expiresAt ? new Date(apiKey.expiresAt) : new Date(Date.now() + DAY_MS)),
  }));
  const [confirmRevoke, setConfirmRevoke] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isPending, setIsPending] = useState(false);

  const run = async (action: () => Promise<{ ok: true } | { ok: false; reason: ApiKeyRefusal }>, failure: string) => {
    setError(null);
    setIsPending(true);
    try {
      const result = await action();
      if (!result.ok) setError(t(`refused.${result.reason}`));
      return result.ok;
    } catch {
      setError(t(failure));
      return false;
    } finally {
      setIsPending(false);
    }
  };

  const saveScope = async () => {
    const refusal = scopeRefusal(scope);
    if (refusal) return setError(t(`refused.${refusal}`));
    await run(async () => {
      const result = await updateApiKeyScope(apiKey.id, scope);
      if (result.ok) {
        onChanged(result.key);
        setEditing(null);
      }
      return result;
    }, 'scopeFailed');
  };

  const saveExpiry = async () => {
    const expiresAt = expiry.never ? null : futureIso(expiry.local);
    if (!expiry.never && expiresAt === null) return setError(t('refused.expiryInvalid'));
    await run(async () => {
      const result = await setApiKeyExpiry(apiKey.id, expiresAt);
      if (result.ok) {
        onChanged(result.key);
        setEditing(null);
      }
      return result;
    }, 'expiryFailed');
  };

  const revoke = async () => {
    setConfirmRevoke(false);
    const ok = await run(() => revokeApiKey(apiKey.id), 'revokeFailed');
    if (ok) onRevoked(apiKey.id);
  };

  return (
    <AppSurface variant="outlined" elevation={0} p={2} mb={1}>
      <div data-testid="api-key-row" data-key-id={apiKey.id}>
        <AppText fontWeight="bold">{t('keyHeading', { name: apiKey.name, hint: apiKey.hint })}</AppText>
        <AppText>
          {t('issuedAt', { issuedAt: formatDate(apiKey.issuedAt) })}{' '}
          {apiKey.expiresAt === null
            ? t('neverExpires')
            : apiKey.expired
              ? t('expired', { expiresAt: formatDate(apiKey.expiresAt) })
              : t('expires', { expiresAt: formatDate(apiKey.expiresAt) })}
        </AppText>
        {apiKey.noPermission ? (
          <AppText color="error">{t('scopeNone')}</AppText>
        ) : (
          <AppText>
            {apiKey.restricted ? t('scopeRoles', { roles: apiKey.roles.map((r) => r.name).join(', ') }) : t('scopeAll')}
          </AppText>
        )}
        {error && <AppText color="error">{error}</AppText>}
        {editing === 'scope' && (
          <>
            <ScopeInput roleOptions={roleOptions} value={scope} onChange={setScope} />
            <AppButton variant="outlined" onClick={saveScope} disabled={isPending}>
              {t('saveScope')}
            </AppButton>
          </>
        )}
        {editing === 'expiry' && (
          <>
            <ExpiryInput label={t('keyExpiryLabel')} value={expiry} onChange={setExpiry} testId="api-key-change-expiry" />
            <AppButton variant="outlined" onClick={saveExpiry} disabled={isPending}>
              {t('saveExpiry')}
            </AppButton>
          </>
        )}
        <AppBox display="flex" gap={1} mt={1}>
          <AppButton variant="text" onClick={() => setEditing(editing === 'scope' ? null : 'scope')} disabled={isPending}>
            {t('changeScope')}
          </AppButton>
          <AppButton variant="text" onClick={() => setEditing(editing === 'expiry' ? null : 'expiry')} disabled={isPending}>
            {t('changeExpiry')}
          </AppButton>
          <AppButton variant="text" color="error" onClick={() => setConfirmRevoke(true)} disabled={isPending}>
            {t('revoke')}
          </AppButton>
        </AppBox>
        <AppDialog
          open={confirmRevoke}
          onClose={() => setConfirmRevoke(false)}
          title={t('revokeConfirmTitle')}
          actions={
            <>
              <AppButton variant="text" onClick={() => setConfirmRevoke(false)}>
                {t('cancel')}
              </AppButton>
              <AppButton color="error" onClick={revoke}>
                {t('revokeConfirm')}
              </AppButton>
            </>
          }
        >
          <AppText>{t('revokeConfirmBody', { name: apiKey.name })}</AppText>
        </AppDialog>
      </div>
    </AppSurface>
  );
};

/**
 * API key section of the account settings page (Issue #1124). Lists the
 * user's keys -- name, hint, expiry and what each may do -- and issues new
 * ones. A key is either allowed every permission of the account or limited to
 * some of the user's roles (and Creator / Assignee). A new key is shown once,
 * in the response to the issue request; leaving the page discards it.
 */
const ApiKeyPanel: FC<ApiKeyPanelProps> = () => {
  const t = useTranslations('ApiKey');
  const [overview, setOverview] = useState<ApiKeyOverview | null>(null);
  const [newKey, setNewKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isPending, setIsPending] = useState(false);
  const [name, setName] = useState('');
  const [expiry, setExpiry] = useState<Expiry>({ never: false, local: '' });
  const [scope, setScope] = useState<Scope>({ restricted: false, roleIds: [] });

  const load = useCallback(() => {
    listApiKeys()
      .then((o) => {
        setOverview(o);
        setExpiry({
          never: o.defaultExpiryDays === null,
          local: toLocalInput(new Date(Date.now() + (o.defaultExpiryDays ?? 90) * DAY_MS)),
        });
      })
      .catch(() => setError(t('loadFailed')));
  }, [t]);

  useEffect(load, [load]);

  const issue = async () => {
    setError(null);
    if (name.trim().length === 0) return setError(t('refused.nameInvalid'));
    const expiresAt = expiry.never ? null : futureIso(expiry.local);
    if (!expiry.never && expiresAt === null) return setError(t('refused.expiryInvalid'));
    const refusal = scopeRefusal(scope);
    if (refusal) return setError(t(`refused.${refusal}`));
    setIsPending(true);
    try {
      const result = await issueApiKey({ name: name.trim(), expiresAt, ...scope });
      if (!result.ok) {
        setError(t(`refused.${result.reason}`));
        return;
      }
      setNewKey(result.apiKey);
      setOverview((o) => (o ? { ...o, keys: [result.key, ...o.keys] } : o));
      setName('');
      setScope({ restricted: false, roleIds: [] });
    } catch {
      setError(t('issueFailed'));
    } finally {
      setIsPending(false);
    }
  };

  const replaceKey = (key: ApiKeySummary) =>
    setOverview((o) => (o ? { ...o, keys: o.keys.map((k) => (k.id === key.id ? key : k)) } : o));
  const dropKey = (id: string) => setOverview((o) => (o ? { ...o, keys: o.keys.filter((k) => k.id !== id) } : o));

  const atLimit = overview !== null && overview.keys.length >= overview.maxKeys;

  return (
    <AppSection label={t('title')} mt={2}>
      {overview && overview.keys.length === 0 && <AppText>{t('noKeys')}</AppText>}
      {overview?.keys.map((key) => (
        <ApiKeyRow key={key.id} apiKey={key} roleOptions={overview.roleOptions} onChanged={replaceKey} onRevoked={dropKey} />
      ))}
      {newKey && (
        <AppBox display="flex" alignItems="center" gap={1} mt={2} mb={1}>
          <AppFieldInput
            label={t('newKeyLabel')}
            value={newKey}
            fullWidth
            readOnly
            endAction={
              <AppInputAction
                position="end"
                iconName="ContentCopy"
                iconFontSize="small"
                size="small"
                title={t('copy')}
                onClick={() => navigator.clipboard.writeText(newKey)}
              />
            }
          />
        </AppBox>
      )}
      {newKey && <AppText>{t('shownOnce')}</AppText>}
      {error && <AppText color="error">{error}</AppText>}
      {overview && (
        <AppBox mt={3}>
          <div data-testid="api-key-issue-form">
          <AppText fontWeight="bold">{t('issueHeading')}</AppText>
          <AppFieldInput label={t('nameLabel')} value={name} onChange={setName} maxLength={100} testId="api-key-name" />
          <ExpiryInput label={t('newKeyExpiryLabel')} value={expiry} onChange={setExpiry} testId="api-key-issue-expiry" />
          <ScopeInput roleOptions={overview.roleOptions} value={scope} onChange={setScope} />
          <AppButton variant="outlined" onClick={issue} disabled={isPending || atLimit} className="whitespace-nowrap">
            {t('issue')}
          </AppButton>
          {atLimit && <AppText>{t('limitReached', { max: String(overview.maxKeys) })}</AppText>}
          </div>
        </AppBox>
      )}
    </AppSection>
  );
};

export default ApiKeyPanel;
