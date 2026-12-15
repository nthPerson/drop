/** 26 Crockford base-32 characters, as the server writes every id. */
const ULID = /^[0-9A-HJKMNP-TV-Z]{26}$/;

/**
 * Whether `value` is an id as the server writes them. Check any id that did not come straight from
 * a server answer (an address, storage, a drag) before it goes into a request path or body.
 */
export function isUlid(value: unknown): value is string {
  return typeof value === "string" && ULID.test(value);
}
