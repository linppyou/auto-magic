export const GMAIL_URL = 'https://gmail.com/';
export const MAIL_ORIGIN = 'https://mail.google.com';
export const SETTINGS_HASH = '#settings/general';
export const LANGUAGE_MESSAGE = 'auto-magic:gmail-display-language';

export function isEnglish(language) {
  return typeof language === 'string' && /^en(?:[-_]|$)/i.test(language);
}

export function gmailAccountPath(url) {
  if (url.origin !== MAIL_ORIGIN) return null;
  return /^\/mail\/(?:u\/\d+\/)?$/.test(url.pathname) ? url.pathname : null;
}
