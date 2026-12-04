import { createHmac } from 'node:crypto';
import { expect, test } from '@playwright/test';

// Factor seeds and recovery codes must never enter screenshots, traces or video.
test.use({ trace: 'off', screenshot: 'off', video: 'off' });

function totp(secret: string): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = '';
  for (const letter of secret.replace(/=+$/, '')) bits += alphabet.indexOf(letter).toString(2).padStart(5, '0');
  const seed = Buffer.from((bits.match(/.{8}/g) ?? []).map(value => parseInt(value, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const digest = createHmac('sha1', seed).update(counter).digest();
  const value = digest.readUInt32BE(digest[digest.length - 1] & 15) & 0x7fffffff;
  return String(value % 1000000).padStart(6, '0');
}

test('authenticator enrollment, recovery sign-in and disable preserve the current session', async ({ page }) => {
  test.skip(!process.env.E2E_MFA_EMAIL || !process.env.E2E_MFA_PASSWORD,
    'Requires an explicitly provisioned disposable tester with enrollment available and MFA initially disabled');
  const email = process.env.E2E_MFA_EMAIL!;
  const password = process.env.E2E_MFA_PASSWORD!;
  const signIn = async () => {
    await page.goto('/login');
    await page.getByLabel('Work email', { exact: true }).fill(email);
    await page.getByLabel('Password', { exact: true }).fill(password);
    await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  };
  await signIn();
  await expect(page).toHaveURL(/\/app(?:\/|$)/);
  await page.goto('/app/settings');
  const region = page.getByRole('region', { name: 'Authenticator security', exact: true });
  await expect(region.getByText('Not enabled.', { exact: true })).toBeVisible();
  await region.getByLabel('Current password', { exact: true }).fill(password);
  await region.getByRole('button', { name: 'Set up authenticator', exact: true }).click();
  const key = region.locator('code');
  await expect(key).toBeVisible();
  await region.getByLabel('Authenticator code', { exact: true }).fill(totp((await key.textContent())!.trim()));
  await region.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
  const recovery = region.getByRole('status').locator('code');
  await expect(recovery).toHaveCount(10);
  const codes = await recovery.allTextContents();
  await region.getByRole('button', { name: 'I saved my recovery codes', exact: true }).click();
  await expect(region.locator('code')).toHaveCount(0);
  await page.getByRole('button', { name: 'Sign out', exact: true }).click();
  await signIn();
  await page.getByLabel('Authenticator or recovery code', { exact: true }).fill(codes[0]);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page).toHaveURL(/\/app(?:\/|$)/);
  await page.goto('/app/settings');
  await expect(region.getByText('Enabled. 9 recovery codes remaining.', { exact: true })).toBeVisible();
  await region.getByLabel('Current password', { exact: true }).fill(password);
  await region.getByLabel('Authenticator or recovery code', { exact: true }).fill(codes[1]);
  await region.getByRole('button', { name: 'Disable authenticator', exact: true }).click();
  await expect(region.getByText('Not enabled.', { exact: true })).toBeVisible();
  await page.reload();
  await expect(region.getByText('Not enabled.', { exact: true })).toBeVisible();
});
