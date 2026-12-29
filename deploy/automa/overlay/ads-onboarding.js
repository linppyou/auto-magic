import { ADS_ORIGIN } from './ads-language.js';

export const ADS_ONBOARDING_MESSAGE = 'auto-magic:ads-business-onboarding';

export function onboardingPage(url) {
  return url.origin === ADS_ORIGIN && /^\/aw\/campaigns\/new(?:\/|$)/.test(url.pathname);
}

export function normalizeWebsiteUrl(input) {
  if (typeof input !== 'string') return null;
  const text = input.trim();
  if (!text || /\s|\\/.test(text) || text.length > 2048) return null;
  try {
    const url = new URL(text.includes('://') ? text : 'https://' + text);
    return ['http:', 'https:'].includes(url.protocol) && url.hostname.includes('.')
      && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

export const BUSINESS_FIELDS = {
  description: 'Describe what makes your business unique',
  products: 'What specific products or services are you advertising in this campaign?',
  pages: 'Select web pages to get relevant image suggestions for your ads',
};

export const ACCOUNT_FIELDS = [
  { name: 'Billing country', matches: value => /^United States$/i.test(value) },
  { name: 'Time zone', matches: value => /\bLos Angeles(?: Time)?$/i.test(value) },
  { name: 'Currency', matches: value => /^(?:US Dollar(?: \(USD(?: \$)?\))?|USD)$/i.test(value) },
];
