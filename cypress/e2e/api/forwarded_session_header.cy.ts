// Hand-written — not part of the generated entity test set.
// The forwarded-session request header (lib/auth/forwarded-session.ts) is set only by proxy.ts.
// A client that sends one itself must get nothing from it: an unsigned or wrongly signed value is
// ignored where the proxy does not run (/api/*), and deleted by the proxy where it does.
const HEADER = 'x-app-forwarded-session';

function forgedValue(userId: string): string {
  const payload = { s: { user: { id: userId }, expires: '2999-01-01T00:00:00.000Z' }, t: Date.now() };
  const b64 = btoa(JSON.stringify(payload)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${b64}.${'A'.repeat(43)}`;
}

describe('API: forged forwarded-session header', () => {
  it('an API route not behind the proxy ignores a forged value (401 without a session)', () => {
    cy.request({
      method: 'GET',
      url: '/api/notifications',
      headers: { [HEADER]: forgedValue('any-user-id') },
      failOnStatusCode: false,
    }).then((res) => {
      expect(res.status).to.eq(401);
    });
  });

  it('a protected page behind the proxy still sends an anonymous request to /login', () => {
    cy.request({
      method: 'GET',
      url: '/en/user',
      headers: { [HEADER]: forgedValue('any-user-id') },
      followRedirect: false,
      failOnStatusCode: false,
    }).then((res) => {
      expect(res.status).to.be.within(300, 399);
      expect(res.redirectedToUrl ?? res.headers.location).to.include('/login');
    });
  });
});
