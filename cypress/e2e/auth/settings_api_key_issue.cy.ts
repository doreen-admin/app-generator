// Hand-written -- not part of the generated entity test set.
// The account settings page lists the user's API keys and issues new ones through Server Actions (Issue #1124).
// A new key is shown once and works alongside the keys already issued; the stored value is the key's hash, and a
// later visit to the page shows no key. The owner names each key, picks, changes and clears its expiry (default 90
// days, or none), limits it to some of their roles or lets it use every permission, and revokes it; an expired key is
// shown as expired and rejected. Verified by: settings_api_key_issue.cy.ts.
type SettingsSaveUserSeed = { apiKey: string; email: string; password: string; userId: string };
type StoredApiKey = { id: string; name: string; hash: string; hint: string; expiresAt: string | null; restricted: boolean; roleNames: string[] };
type ApiKeyStorage = { keys: StoredApiKey[]; hash: string | null; issuedAt: string | null; expiresAt: string | null };

const NAME = 'Settings Save Test User';
const DAY = 86_400_000;

function openOwnSettingsView() {
  cy.visit('/en/setting');
  cy.contains(NAME).click();
  cy.url().should('match', /\/setting\/view\/[^/]+$/);
  cy.contains('button', 'API keys').click();
}

const issueForm = () => cy.get('[data-testid="api-key-issue-form"]');
const keyRow = (name: string) => cy.contains('[data-testid="api-key-row"]', `${name} (`);
const shownKey = () => cy.get('input[type="text"]').filter((_, el) => (el as HTMLInputElement).value.startsWith('mk_'));
const storage = (email: string) => cy.task<ApiKeyStorage>('db:getApiKeyStorage', email);

function login(seed: SettingsSaveUserSeed) {
  cy.visit('/en/login');
  cy.get('input[name="email"]').type(seed.email);
  cy.get('input[name="password"]').type(seed.password);
  cy.get('button[type="submit"]').click();
  cy.contains(NAME).should('be.visible');
}

function issueKey(name: string) {
  issueForm().find('[data-testid="api-key-name"]').clear().type(name);
  issueForm().contains('button', 'Issue API key').click();
  cy.contains('It is shown only once').should('be.visible');
}

describe('Settings: API keys', () => {
  beforeEach(() => {
    Cypress.session.clearAllSavedSessions();
    cy.clearCookies();
    cy.clearLocalStorage();
    cy.task('db:reset');
  });

  it('shows a new key once, keeps the existing key working and stores only the hash', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      login(seed);
      const url = `/api/setting/${seed.userId}`;
      cy.request({ url, headers: { 'X-API-Key': seed.apiKey } }).its('status').should('eq', 200);

      openOwnSettingsView();
      // The existing key is listed by name and hint, never by value.
      keyRow('settings').should('contain.text', seed.apiKey.slice(0, 9));
      shownKey().should('not.exist');

      issueKey('CI deploy');
      shownKey()
        .should('have.length', 1)
        .invoke('val')
        .then((shown) => {
          const newKey = String(shown);
          expect(newKey).to.match(/^mk_[0-9a-f]{64}$/);
          expect(newKey).to.not.eq(seed.apiKey);

          cy.request({ url, headers: { 'X-API-Key': newKey } }).its('status').should('eq', 200);
          cy.request({ url, headers: { 'X-API-Key': seed.apiKey } }).its('status').should('eq', 200);

          cy.task<string>('apiKey:hash', newKey).then((newHash) => {
            storage(seed.email).then((s) => {
              expect(s.keys).to.have.length(2);
              const created = s.keys.find((k) => k.name === 'CI deploy');
              expect(created?.hash).to.eq(newHash);
              expect(created?.hint).to.eq(newKey.slice(0, 9));
              expect(created?.restricted, 'a key uses every permission unless limited').to.eq(false);
            });
          });
          keyRow('CI deploy').should('contain.text', 'Can use every permission of your account.');

          // Leaving and coming back: the page no longer shows any key value.
          openOwnSettingsView();
          keyRow('CI deploy').should('be.visible');
          shownKey().should('not.exist');
          cy.get('body').should('not.contain.text', newKey);
        });
    });
  });

  it('revokes one key at once and leaves the others working', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      login(seed);
      openOwnSettingsView();
      issueKey('second');
      shownKey().invoke('val').then((shown) => {
        const secondKey = String(shown);
        const url = `/api/setting/${seed.userId}`;
        keyRow('settings').contains('button', 'Revoke').click();
        cy.contains('[role="dialog"]', 'stops working immediately').contains('button', 'Revoke').click();
        cy.contains('[data-testid="api-key-row"]', 'settings (').should('not.exist');

        cy.request({ url, headers: { 'X-API-Key': seed.apiKey }, failOnStatusCode: false }).its('status').should('eq', 401);
        cy.request({ url, headers: { 'X-API-Key': secondKey } }).its('status').should('eq', 200);
        storage(seed.email).then((s) => expect(s.keys.map((k) => k.name)).to.deep.eq(['second']));
      });
    });
  });

  it('issues a key limited to selected roles and changes its roles later', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      login(seed);
      openOwnSettingsView();
      issueForm().contains('label', 'Limit to selected roles').click();
      // With no role ticked the key is refused before anything is stored.
      issueForm().find('[data-testid="api-key-name"]').clear().type('limited');
      issueForm().contains('button', 'Issue API key').click();
      cy.contains('Select at least one role').should('be.visible');
      storage(seed.email).its('keys').should('have.length', 1);

      issueForm().contains('label', 'Creator').click();
      issueForm().contains('button', 'Issue API key').click();
      cy.contains('It is shown only once').should('be.visible');
      keyRow('limited').should('contain.text', 'Limited to: Creator.');
      storage(seed.email).then((s) => {
        const limited = s.keys.find((k) => k.name === 'limited');
        expect(limited?.restricted).to.eq(true);
        expect(limited?.roleNames).to.deep.eq(['Creator']);
      });

      // Back to every permission.
      keyRow('limited').contains('button', 'Change roles').click();
      keyRow('limited').contains('label', 'Limit to selected roles').click();
      keyRow('limited').contains('button', 'Save roles').click();
      keyRow('limited').should('contain.text', 'Can use every permission of your account.');
      storage(seed.email).then((s) => {
        const limited = s.keys.find((k) => k.name === 'limited');
        expect(limited?.restricted).to.eq(false);
        expect(limited?.roleNames).to.deep.eq([]);
      });
    });
  });

  it('preselects the 90-day default for a new key and leaves existing keys alone', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      cy.task('db:setApiKeyExpiry', { email: seed.email, expiresAt: null });
      login(seed);
      openOwnSettingsView();
      keyRow('settings').should('contain.text', 'Never expires.');

      issueForm().find('[data-testid="api-key-issue-expiry"]').invoke('val').then((value) => {
        const days = (new Date(String(value)).getTime() - Date.now()) / DAY;
        expect(days, 'preselected days').to.be.within(89, 91);
      });
      issueKey('ninety');
      storage(seed.email).then((s) => {
        const created = s.keys.find((k) => k.name === 'ninety');
        const days = (new Date(String(created?.expiresAt)).getTime() - Date.now()) / DAY;
        expect(days, 'stored expiry in days').to.be.within(89, 91);
        expect(s.keys.find((k) => k.name === 'settings')?.expiresAt, 'the existing key keeps its expiry').to.eq(null);
      });
      keyRow('ninety').should('contain.text', 'Expires ');
    });
  });

  it('issues a key that never expires, then picks a date for it and clears it again', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      login(seed);
      openOwnSettingsView();

      issueForm().contains('label', 'Never expires').click();
      issueForm().find('[data-testid="api-key-issue-expiry"]').should('not.exist');
      issueKey('forever');
      keyRow('forever').should('contain.text', 'Never expires.');
      storage(seed.email).then((s) => expect(s.keys.find((k) => k.name === 'forever')?.expiresAt).to.eq(null));

      keyRow('forever').contains('button', 'Change expiry').click();
      keyRow('forever').contains('label', 'Never expires').click();
      keyRow('forever').find('[data-testid="api-key-change-expiry"]').clear().type('2031-02-03T04:05');
      keyRow('forever').contains('button', 'Save expiry').click();
      keyRow('forever').should('contain.text', 'Expires ');
      storage(seed.email).then((s) => {
        const expiresAt = s.keys.find((k) => k.name === 'forever')?.expiresAt;
        expect(new Date(String(expiresAt)).getTime()).to.eq(new Date('2031-02-03T04:05').getTime());
      });

      keyRow('forever').contains('button', 'Change expiry').click();
      keyRow('forever').contains('label', 'Never expires').click();
      keyRow('forever').contains('button', 'Save expiry').click();
      keyRow('forever').should('contain.text', 'Never expires.');
      storage(seed.email).then((s) => expect(s.keys.find((k) => k.name === 'forever')?.expiresAt).to.eq(null));
    });
  });

  it('refuses a past expiry without storing a key', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      login(seed);
      openOwnSettingsView();
      issueForm().find('[data-testid="api-key-name"]').type('past');
      issueForm().find('[data-testid="api-key-issue-expiry"]').clear().type('2001-01-01T00:00');
      issueForm().contains('button', 'Issue API key').click();
      cy.contains('Choose an expiry in the future').should('be.visible');
      storage(seed.email).its('keys').should('have.length', 1);
    });
  });

  it('shows an elapsed expiry as expired and rejects the key', () => {
    cy.task<SettingsSaveUserSeed>('db:seedSettingsSaveUser').then((seed) => {
      cy.task('db:setApiKeyExpiry', { email: seed.email, expiresAt: new Date(Date.now() - 60_000).toISOString() });
      login(seed);
      cy.request({ url: `/api/setting/${seed.userId}`, headers: { 'X-API-Key': seed.apiKey }, failOnStatusCode: false })
        .its('status').should('eq', 401);
      openOwnSettingsView();
      keyRow('settings').should('contain.text', 'Expired ');
    });
  });
});
