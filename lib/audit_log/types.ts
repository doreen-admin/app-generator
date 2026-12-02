import type { ModelPermissions } from '@/lib/authz';

export type AuditLogActor = { id: string; name: string };

export type AuditLog = {
  id: string;
  target_table: string | null;
  target_id: string | null;
  action: string;
  actor_user_id: string | null;
  actor_user?: AuditLogActor | null;
  metadata?: Record<string, unknown> | null;
  /** Issue #1306: server-generated id of the request that wrote the row; null outside a request. */
  request_id?: string | null;
  /** The API key the request that wrote the row authenticated with (Issue #1124). */
  api_key_id?: string | null;
  created_at: Date | string;
};

export type UserOption = {
  id: string;
  label: string;
};

export type AuditLogDetail = AuditLog;

export type AuditLogDetailPageProps = Readonly<{
  params: Promise<{
    id: string;
  }>
}>;

export type FormViewProps = Readonly<{
  src: {
    id: string;
    target_table: string | null;
    target_id: string | null;
    action: string;
    actor_user_id: string | null;
    actor_user?: AuditLogActor | null;
    created_at: Date | string;
    metadata?: Record<string, unknown> | null;
  };
  permissions?: ModelPermissions;
}>;

export type FormUpsertProps = Readonly<FormViewProps & {
  isEdit: boolean;
  currentUserId?: string | null;
}>;
