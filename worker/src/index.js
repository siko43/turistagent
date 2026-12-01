// Polar Ridge gate: one Cloudflare Worker in front of Saga's phone line.
//
// POST /voice/<VOICE_TOKEN>  46elks voice_start webhook. Blocks hidden numbers, max 2 calls per number and
//                            10 calls in total per day (Stockholm time), otherwise connects the call to Saga (SIP).
// POST /book                 Saga's create_booking tool. Body: {eventTypeId, start, name, email, language, guests,
//                            caller_id}. On a phone call (caller_id is E.164) the attendee email is
//                            PHONE_BOOKING_EMAIL with +<short number hash>, whatever Saga sends, and the booking
//                            SMS goes out at once. Without a caller id (web) the customer's email is required.
// POST /callback             Saga's request_callback tool. Body: {name, topic, caller_id, email}. Texts the owner
//                            (OWNER_NUMBER) who to contact and why. Max 5 per day.
// POST /sms                  Booking SMS for an existing booking. Body: {booking_uid, caller_id}. The Worker reads
//                            the booking from Cal.com and texts tour, time and a calendar link to the caller.
// GET  /cal/<bookingUid>     The booking as an .ics file (no personal data in it).
//
// Secrets: ELKS_API_USERNAME, ELKS_API_PASSWORD, CALCOM_API_KEY, VOICE_TOKEN, SMS_TOKEN, HASH_SALT, SIP_URI,
// PHONE_BOOKING_EMAIL, OWNER_NUMBER, ALLOWLIST_HASHES (comma-separated hashes of numbers that skip the per-number limits; the daily totals still apply).
// KV never stores phone numbers in clear text: per-number keys use SHA-256(HASH_SALT + number).

export const LIMITS = { callsPerNumber: 2, callsTotal: 10, smsPerNumber: 2, smsTotal: 20, callbacksTotal: 5 };
export const TTL_SECONDS = 48 * 3600;
// A booking must be this fresh to get an SMS: Saga sends it right after create_booking, so an old booking uid
// (from earlier, or guessed) never triggers a text.
export const MAX_BOOKING_AGE_MS = 30 * 60 * 1000;
const TIMEZONE = "Europe/Stockholm";
const E164 = /^\+[1-9]\d{6,14}$/;
const CAL_API = "https://api.cal.com/v2";
const CAL_VERSION_BOOKINGS = "2026-02-25";
const CAL_VERSION_EVENT_TYPES = "2026-06-12";
// https://46elks.com/docs/ip-addresses (SIP and API/webhook servers)
export const ELKS_IPS = new Set(["176.10.154.205", "85.24.146.136", "176.10.154.199", "85.24.146.132",
  "185.39.146.243", "2001:9b0:2:902::199"]);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === `/voice/${env.VOICE_TOKEN}`) return voice(request, env);
    if (request.method === "POST" && url.pathname === "/sms") return sms(request, env);
    if (request.method === "POST" && url.pathname === "/book") return book(request, env);
    if (request.method === "POST" && url.pathname === "/callback") return callback(request, env);
    const cal = url.pathname.match(/^\/cal\/([A-Za-z0-9_-]{1,64})(?:\.ics)?$/);
    if (request.method === "GET" && cal) return calendar(cal[1], env);
    return new Response("not found", { status: 404 });
  },
};

// ---------- calls ----------

async function voice(request, env) {
  if (!ELKS_IPS.has(request.headers.get("CF-Connecting-IP"))) return new Response("forbidden", { status: 403 });
  const from = String((await request.formData()).get("from") || "");
  // 46elks does not document what a withheld number looks like, so anything that is not E.164 is rejected.
  if (!E164.test(from)) return callAction({ hangup: "reject" });

  const day = today();
  const hash = await hashNumber(from, env);
  const keys = [`calls:${day}:total`, `calls:${day}:${hash}`];
  const [total, mine] = await Promise.all(keys.map((k) => counter(env, k)));
  if (total >= LIMITS.callsTotal) return callAction({ hangup: "busy" });
  if (mine >= LIMITS.callsPerNumber && !allowlisted(hash, env)) return callAction({ hangup: "busy" });
  await Promise.all([bump(env, keys[0], total), bump(env, keys[1], mine)]);
  return callAction({ connect: env.SIP_URI });
}

function callAction(action) {
  return new Response(JSON.stringify(action), { headers: { "content-type": "application/json" } });
}

// ---------- SMS ----------

async function sms(request, env) {
  if (!authorized(request, env)) return new Response("forbidden", { status: 403 });
  let body;
  try { body = await request.json(); } catch { return fail(400, "Body must be JSON"); }

  const to = String(body.caller_id || "");
  if (!E164.test(to)) return fail(400, "No caller phone number: SMS only works on phone calls. The email confirmation still applies.");
  const uid = String(body.booking_uid || "");
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(uid)) return fail(400, "booking_uid must be the uid returned by create_booking");
  const r = await sendBookingSms(uid, to, new URL(request.url).origin, env);
  return r.ok ? Response.json(r) : fail(r.status, r.error);
}

function authorized(request, env) {
  return request.headers.get("Authorization") === `Bearer ${env.SMS_TOKEN}`;
}

// Returns {ok: true, parts, dryrun} or {ok: false, status, error}.
async function sendBookingSms(uid, to, origin, env) {
  const no = (status, error) => ({ ok: false, status, error });
  const sentKey = `sms:booking:${uid}`;
  if (await env.COUNTERS.get(sentKey)) return no(409, "An SMS for this booking was already sent.");

  const booking = await loadBooking(uid, env);
  if (!booking) return no(404, "No such booking. No SMS sent.");
  if (Date.now() - Date.parse(booking.createdAt) > MAX_BOOKING_AGE_MS) return no(410, "Booking is too old for an SMS.");

  const day = today();
  const hash = await hashNumber(to, env);
  const keys = [`sms:${day}:total`, `sms:${day}:${hash}`];
  const [total, mine] = await Promise.all(keys.map((k) => counter(env, k)));
  const overNumber = mine >= LIMITS.smsPerNumber && !allowlisted(hash, env);
  if (total >= LIMITS.smsTotal || overNumber) return no(429, "Daily SMS limit reached. The email confirmation still applies.");

  const sent = await sendSms(to, smsText(booking, `${origin}/cal/${uid}`), env);
  if (!sent) return no(502, "SMS provider error");
  await Promise.all([
    env.COUNTERS.put(sentKey, "1", { expirationTtl: TTL_SECONDS }),
    bump(env, keys[0], total), bump(env, keys[1], mine),
  ]);
  return { ok: true, parts: sent.parts ?? null, dryrun: env.SMS_DRYRUN === "yes" };
}

async function sendSms(to, message, env) {
  const form = new URLSearchParams({ from: env.SMS_FROM, to, message });
  if (env.SMS_DRYRUN === "yes") form.set("dryrun", "yes");
  const resp = await fetch("https://api.46elks.com/a1/sms", {
    method: "POST",
    headers: { Authorization: "Basic " + btoa(`${env.ELKS_API_USERNAME}:${env.ELKS_API_PASSWORD}`) },
    body: form,
  });
  return resp.ok ? resp.json() : null;
}

// ---------- booking ----------

const EMAIL = /^[^\s@<>(),;:"]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}$/;

// Attendee email for phone bookings: PHONE_BOOKING_EMAIL plus "+<first 8 hex of the salted number hash>", so
// bookings from one caller can be grouped without storing the number. The customer gets an SMS instead of email.
export async function phoneBookingEmail(number, env) {
  const [local, domain] = String(env.PHONE_BOOKING_EMAIL || "").split("@");
  if (!local || !domain) return null;
  return `${local}+${(await hashNumber(number, env)).slice(0, 8)}@${domain}`;
}

// Saga's tools get HTTP 200 with a result code for every business outcome: ElevenLabs only passes "HTTP 409" to
// the LLM for error statuses, not the body, so the reason (and what to do next) would be lost.
const RESULT = {
  BOOKED: "BOOKED. The booking is confirmed. Do not call create_booking or check_availability again in this " +
    "conversation. Tell the customer it is booked and end the conversation.",
  SLOT_TAKEN: "SLOT_TAKEN. Someone else has this time. Call check_availability and offer the next free time.",
  NEED_NAME: "NEED_NAME. Ask the customer for their full name, then call create_booking again.",
  NEED_EMAIL: "NEED_EMAIL. This is a web conversation: ask the customer for their email address, then call again.",
  UNKNOWN_TOUR: "UNKNOWN_TOUR. Use one of the event type ids from your instructions.",
  FAILED: "FAILED. The booking was not made. Apologise and offer a human colleague (request_callback).",
};
const answer = (result, extra = {}) => Response.json({ result, message: RESULT[result] ?? result, ...extra });

async function book(request, env) {
  if (!authorized(request, env)) return new Response("forbidden", { status: 403 });
  let body;
  try { body = await request.json(); } catch { return fail(400, "Body must be JSON"); }

  // The caller id comes from the call itself (system__caller_id), never from the LLM.
  const caller = String(body.caller_id || "");
  const phone = E164.test(caller);
  const name = clean(body.name, 80);
  if (!name) return answer("NEED_NAME");
  const email = phone ? await phoneBookingEmail(caller, env) : String(body.email || "").trim();
  if (phone && !email) return answer("FAILED", { detail: "phone bookings are not configured" });
  if (!phone && !EMAIL.test(email)) return answer("NEED_EMAIL");
  const language = ["sv", "en", "de"].includes(body.language) ? body.language : "sv";
  const start = String(body.start || "");
  if (Number.isNaN(Date.parse(start))) return answer("FAILED", { detail: "start must be a start time from check_availability" });

  // Only Polar Ridge tours can be booked through this Worker.
  const headers = { Authorization: `Bearer ${env.CALCOM_API_KEY}` };
  const eventTypeId = Number(body.eventTypeId);
  if (!Number.isInteger(eventTypeId)) return answer("UNKNOWN_TOUR");
  const et = await fetch(`${CAL_API}/event-types/${eventTypeId}`,
    { headers: { ...headers, "cal-api-version": CAL_VERSION_EVENT_TYPES } });
  const slug = et.ok ? (await et.json()).data?.slug : null;
  if (!slug?.startsWith(env.EVENT_SLUG_PREFIX)) return answer("UNKNOWN_TOUR");

  // Idempotent: same attendee (on the phone: same caller) + same tour + same time = the booking already made.
  // A repeated call happens when the first one was abandoned on ElevenLabs' side but still reached us.
  let uid = await existingBooking(email, eventTypeId, start, env);
  let repeated = Boolean(uid);
  if (!uid) {
    const r = await fetch(`${CAL_API}/bookings`, {
      method: "POST",
      headers: { ...headers, "cal-api-version": CAL_VERSION_BOOKINGS, "content-type": "application/json" },
      body: JSON.stringify({
        eventTypeId, start,
        attendee: { name, email, timeZone: TIMEZONE, language },
        metadata: { guests: clean(body.guests, 100), channel: phone ? "phone" : "web" },
      }),
    });
    const data = await r.json().catch(() => ({}));
    uid = r.ok ? data?.data?.uid : null;
    if (!uid) {
      // Two calls at once: the other one may have just booked it for this same customer.
      uid = await existingBooking(email, eventTypeId, start, env);
      repeated = Boolean(uid);
      if (!uid) {
        const detail = JSON.stringify(data?.error?.message ?? data?.error ?? r.status).slice(0, 200);
        return answer(r.status === 409 || /unavailable|not available|already|taken|booked/i.test(detail) ? "SLOT_TAKEN" : "FAILED",
          { detail });
      }
    }
  }
  const extra = { uid, repeated };
  if (!phone) return answer("BOOKED", { ...extra, confirmation: "email" });
  // Only the request that created the booking texts. A repeat never does: the first request keeps running in the
  // Worker even when ElevenLabs abandoned it, and KV is too loose to stop two concurrent sends.
  if (repeated) return answer("BOOKED", { ...extra, confirmation: "sms sent" });
  const s = await sendBookingSms(uid, caller, new URL(request.url).origin, env);
  return answer("BOOKED", { ...extra, confirmation: s.ok ? "sms sent" : "no sms (the booking is still valid)" });
}

// uid of an accepted upcoming booking for this attendee, tour and start time, else null.
async function existingBooking(email, eventTypeId, start, env) {
  const q = new URLSearchParams({ attendeeEmail: email, eventTypeId: String(eventTypeId), status: "upcoming", take: "50" });
  const r = await fetch(`${CAL_API}/bookings?${q}`,
    { headers: { Authorization: `Bearer ${env.CALCOM_API_KEY}`, "cal-api-version": CAL_VERSION_BOOKINGS } });
  if (!r.ok) return null;
  const list = (await r.json()).data;
  const want = Date.parse(start);
  const hit = (Array.isArray(list) ? list : []).find((b) => b.status === "accepted" && Date.parse(b.start) === want &&
    (b.eventTypeId ?? b.eventType?.id) === eventTypeId);
  return hit?.uid ?? null;
}

// ---------- callback to the owner ----------

const CALLBACK = {
  CALLBACK_SENT: "CALLBACK_SENT. A colleague has been told. Tell the customer, and do not call request_callback again.",
  NEED_EMAIL: "NEED_EMAIL. This is a web conversation: ask the customer for their email address, then call again.",
  NEED_DETAILS: "NEED_DETAILS. Ask for the customer's name and what it is about, then call again.",
  LIMIT_REACHED: "LIMIT_REACHED. Ask the customer to email hello@polarridge.example instead.",
  FAILED: "FAILED. Ask the customer to email hello@polarridge.example instead.",
};
const callbackAnswer = (result) => Response.json({ result, message: CALLBACK[result] });

async function callback(request, env) {
  if (!authorized(request, env)) return new Response("forbidden", { status: 403 });
  let body;
  try { body = await request.json(); } catch { return fail(400, "Body must be JSON"); }
  if (!E164.test(env.OWNER_NUMBER || "")) return callbackAnswer("FAILED");

  const caller = String(body.caller_id || "");
  const name = clean(body.name, 40);
  const topic = clean(body.topic, 100);
  const email = String(body.email || "").trim();
  let contact;
  if (E164.test(caller)) contact = `...${caller.slice(-4)} (${caller})`;
  else if (EMAIL.test(email)) contact = email;
  else return callbackAnswer("NEED_EMAIL");
  if (!name || !topic) return callbackAnswer("NEED_DETAILS");

  const key = `callbacks:${today()}:total`;
  const total = await counter(env, key);
  if (total >= LIMITS.callbacksTotal) return callbackAnswer("LIMIT_REACHED");
  if (!await sendSms(env.OWNER_NUMBER, `Återkoppling: ${name}, ${contact}. Ärende: ${topic}`, env)) {
    return callbackAnswer("FAILED");
  }
  await bump(env, key, total);
  return callbackAnswer("CALLBACK_SENT");
}

function clean(value, max) {
  return String(value ?? "").replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, max);
}

const TEXT = {
  // One SMS part = 160 GSM-7 characters. å ä ö and ü are in the GSM-7 basic set, so they don't force UCS-2.
  en: { locale: "en-GB", booked: "booked", cal: "Calendar" },
  sv: { locale: "sv-SE", booked: "bokad", cal: "Kalender" },
  de: { locale: "de-DE", booked: "gebucht", cal: "Kalender" },
};

export function smsText(booking, calUrl) {
  const t = TEXT[booking.language] || TEXT.en;
  const when = new Intl.DateTimeFormat(t.locale, {
    timeZone: TIMEZONE, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(new Date(booking.start));
  // The sender is already "PolarRidge", so the text skips the company name to stay within one part.
  // Intl can emit (narrow) no-break spaces, which are not GSM-7 and would make the SMS UCS-2.
  return `${booking.tour} ${t.booked}, ${when}. ${t.cal}: ${calUrl}`.replace(/[  ]/g, " ");
}

// ---------- calendar ----------

async function calendar(uid, env) {
  const booking = await loadBooking(uid, env);
  if (!booking) return new Response("not found", { status: 404 });
  return new Response(icsFor(booking, new Date()), {
    headers: { "content-type": "text/calendar; charset=utf-8", "content-disposition": 'inline; filename="polar-ridge.ics"' },
  });
}

export function icsFor(booking, now) {
  const stamp = (d) => new Date(d).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
  const esc = (s) => String(s).replace(/[\\;,]/g, (c) => "\\" + c).replace(/\n/g, "\\n");
  // RFC 5545: CRLF line endings, UID + DTSTAMP required, DTSTART required without METHOD. Lines stay < 75 octets.
  return [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Polar Ridge Adventures//Saga//EN", "CALSCALE:GREGORIAN",
    "BEGIN:VEVENT",
    `UID:${booking.uid}@polarridge`,
    `DTSTAMP:${stamp(now)}`,
    `DTSTART:${stamp(booking.start)}`,
    `DTEND:${stamp(booking.end)}`,
    `SUMMARY:${esc(booking.tour)} - Polar Ridge`,
    "LOCATION:Kiruna",
    "END:VEVENT", "END:VCALENDAR", "",
  ].join("\r\n");
}

// ---------- Cal.com: the booking is the only source of tour and time ----------

// Returns {uid, tour, start, end, language, createdAt} for an accepted Polar Ridge booking, else null.
// The booking's own title holds the guest's name, so the tour name comes from the event type instead.
async function loadBooking(uid, env) {
  const headers = { Authorization: `Bearer ${env.CALCOM_API_KEY}` };
  const r = await fetch(`${CAL_API}/bookings/${encodeURIComponent(uid)}`,
    { headers: { ...headers, "cal-api-version": CAL_VERSION_BOOKINGS } });
  if (!r.ok) return null;
  const b = (await r.json()).data;
  if (!b || Array.isArray(b) || b.uid !== uid || b.status !== "accepted") return null;
  if (!b.eventType?.slug?.startsWith(env.EVENT_SLUG_PREFIX)) return null;

  const e = await fetch(`${CAL_API}/event-types/${b.eventType.id}`,
    { headers: { ...headers, "cal-api-version": CAL_VERSION_EVENT_TYPES } });
  if (!e.ok) return null;
  const tour = (await e.json()).data?.title;
  if (!tour) return null;
  return { uid, tour, start: b.start, end: b.end, language: b.attendees?.[0]?.language, createdAt: b.createdAt };
}

// ---------- counters ----------

function fail(status, message) {
  return Response.json({ ok: false, error: message }, { status });
}

function today() {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: TIMEZONE }).format(new Date()); // YYYY-MM-DD
}

export async function hashNumber(number, env) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`${env.HASH_SALT}:${number}`));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// Numbers in the allowlist skip the per-number limits (for testing). The daily totals still apply to them.
export function allowlisted(hash, env) {
  return String(env.ALLOWLIST_HASHES || "").split(",").map((h) => h.trim()).includes(hash);
}

async function counter(env, key) {
  return parseInt((await env.COUNTERS.get(key)) || "0", 10);
}

async function bump(env, key, current) {
  await env.COUNTERS.put(key, String(current + 1), { expirationTtl: TTL_SECONDS });
}
