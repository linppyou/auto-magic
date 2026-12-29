export const ADS_ORIGIN = 'https://ads.google.com';
export const ADS_PREFERENCES = '/aw/preferences';
export const ADS_LANGUAGE_MESSAGE = 'auto-magic:ads-display-language';

const accountKeys = ['ocid', 'euid', 'authuser'];
const routeKeys = [...accountKeys, '__u', 'uscid'];

export function adsWorkspace(url) {
  return url.origin === ADS_ORIGIN && url.pathname.startsWith('/aw/')
    && !/\/(?:signup|onboarding|createaccount|selectaccount)(?:\/|$)/i.test(url.pathname);
}

export function adsAccount(url) {
  return Object.fromEntries(accountKeys
    .filter(key => url.searchParams.has(key))
    .map(key => [key, url.searchParams.get(key)]));
}

export function sameAdsAccount(url, account) {
  return Object.entries(account).every(([key, value]) =>
    accountKeys.includes(key) && url.searchParams.get(key) === value);
}

export function adsPreferences(url) {
  const preferences = new URL(ADS_PREFERENCES, ADS_ORIGIN);
  for (const key of routeKeys) {
    if (url.searchParams.has(key)) preferences.searchParams.set(key, url.searchParams.get(key));
  }
  return preferences;
}

const normalized = value => value.normalize('NFKC').replace(/\p{Cf}/gu, '')
  .replace(/\s+/g, ' ').trim().toLowerCase();

function localizedName(locale, type, code) {
  try {
    return normalized(new Intl.DisplayNames(locale || 'en', { type }).of(code));
  } catch {
    return '';
  }
}

export function englishDisplayChoice(label, locale) {
  const name = normalized(label);
  const english = localizedName(locale, 'language', 'en');
  return [english, 'english', 'الإنجليزية', 'الإنكليزية'].filter(Boolean).some(language =>
    name === language || name.startsWith(language + ' ('));
}

export function englishUSChoice(label, locale) {
  const name = normalized(label);
  const english = localizedName(locale, 'language', 'en');
  const us = localizedName(locale, 'region', 'US');
  return ['english (united states)', 'english (us)', 'الإنجليزية (الولايات المتحدة)',
    english && us && english + ' (' + us + ')'].filter(Boolean).includes(name);
}
