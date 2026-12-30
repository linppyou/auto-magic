// Gmail ignores dots in the local part and treats Googlemail as the same domain.
export function accountEmailKey(email) {
  if (typeof email !== 'string') return '';
  return email.trim().toLowerCase().replace(
    /^([^@]+)@(?:gmail|googlemail)\.com$/,
    (_, username) => username.replaceAll('.', '') + '@gmail.com',
  );
}
