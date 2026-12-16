import { checkPassword } from './password';

describe('checkPassword', () => {
  it('rejects short passwords', () => {
    const r = checkPassword('abc12');
    expect(r.ok).toBe(false);
    expect(r.problems.join(' ')).toMatch(/at least 10/);
  });
  it.each(['password', 'password1234', 'qwertyuiop', '1111111111', 'abcdefghijk', 'Password!!'])('rejects common %s', (pw) => {
    expect(checkPassword(pw).ok).toBe(false);
  });
  it('rejects passwords built from the email', () => {
    expect(checkPassword('marisol2026!', 'marisol@example.com').ok).toBe(false);
  });
  it('accepts a long passphrase', () => {
    const r = checkPassword('lantern orchard ferry 9');
    expect(r.ok).toBe(true);
    expect(r.score).toBeGreaterThanOrEqual(3);
  });
});
