import { siteConfig } from '@/lib/site-config';

/** Used when `siteConfig.auth.apiKeyMaxPerUser` is removed or not a positive integer. */
export const FALLBACK_API_KEY_MAX_PER_USER = 10;

/** How many API keys one user may hold (Issue #1124). */
export function getApiKeyMaxPerUser(): number {
  const configured = (siteConfig.auth as { apiKeyMaxPerUser?: number }).apiKeyMaxPerUser;
  return Number.isInteger(configured) && (configured as number) > 0 ? (configured as number) : FALLBACK_API_KEY_MAX_PER_USER;
}
