// Unit tests for the Worker. They run in Node with vitest: the Worker only uses web-standard APIs
// (fetch, Request, Response, crypto.subtle, Intl), so no Workers runtime is needed. Cal.com and 46elks are
// stubbed through global fetch; KV is an in-memory map that records every key and TTL.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import worker, { LIMITS, MAX_BOOKING_AGE_MS, TTL_SECONDS, allowlisted, hashNumber, icsFor, phoneBookingEmail, smsText } from "../src/index.js";

const ORIGIN = "https://polarridge.example-subdomain-thirty-chars.workers.dev"; // long on purpose: SMS length
const ELKS_IP = "176.10.154.199";
const CALLER = "+46700000001";
const UID = "aB3dE5fG7hJ9kL1mN3pQ5r"; // 22 chars, like real Cal.com uids

function fakeKV() {
  const store = new Map();
  return {
    store,
    get: async (k) => store.get(k)?.value ?? null,
    put: async (k, value, opts) => { store.set(k, { value, ttl: opts?.expirationTtl }); },
  };
}

let env, sentSms, calBookings, calPosts, calLookups;

function booking(over = {}) {
  return {
    uid: UID, status: "accepted", title: "Northern Lights Hunt between Host and Test Guest",
    start: "2026-12-05T15:00:00.000Z", end: "2026-12-05T19:00:00.000Z",
    createdAt: new Date(Date.now() - 60_000).toISOString(),
    eventType: { id: 8118388, slug: "polar-ridge-northern-lights" },
    attendees: [{ name: "Test Guest", email: "test.guest@example.com", language: "sv" }],
    ...over,
  };
}

beforeEach(() => {
  env = {
    COUNTERS: fakeKV(), VOICE_TOKEN: "voicetok", SMS_TOKEN: "smstok", HASH_SALT: "salt",
    SIP_URI: "sip:+46700000099@sip.rtc.elevenlabs.io:5060;transport=tcp", SMS_FROM: "PolarRidge",
    SMS_DRYRUN: "no", EVENT_SLUG_PREFIX: "polar-ridge-",
    ELKS_API_USERNAME: "u", ELKS_API_PASSWORD: "p", CALCOM_API_KEY: "cal_test",
    PHONE_BOOKING_EMAIL: "owner@gmail.com", OWNER_NUMBER: "+46700000555",
  };
  sentSms = [];
  calBookings = { [UID]: booking() };
  calPosts = [];
  calLookups = [];
  vi.stubGlobal("fetch", vi.fn(async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.46elks.com/a1/sms")) {
      sentSms.push(Object.fromEntries(new URLSearchParams(init.body)));
      return Response.json({ status: "created", parts: 1 });
    }
    if (u.endsWith("/v2/bookings") && init.method === "POST") {
      const req = JSON.parse(init.body);
      calPosts.push(req);
      // Like Cal.com: a time that is already booked (by anyone) -> 409.
      const busy = Object.values(calBookings).some((x) => x.status === "accepted" && Date.parse(x.start) === Date.parse(req.start)
        && x.eventType.id === req.eventTypeId);
      if (req.start === "2026-12-24T09:00:00.000Z" || busy) {
        return Response.json({ status: "error", error: { message: "This time slot is no longer available" } }, { status: 409 });
      }
      if (req.start === "2026-12-25T09:00:00.000Z") return Response.json({ status: "error", error: { message: "boom" } }, { status: 500 });
      const uid = `new${calPosts.length}`;
      calBookings[uid] = booking({ uid, start: new Date(req.start).toISOString(), attendees: [req.attendee],
        eventType: { id: req.eventTypeId, slug: "polar-ridge-northern-lights" } });
      return Response.json({ status: "success", data: { uid, status: "accepted" } }, { status: 201 });
    }
    if (u.includes("/v2/bookings?")) {
      const q = new URL(u).searchParams;
      calLookups.push(Object.fromEntries(q));
      const data = Object.values(calBookings).filter((x) => x.status === "accepted"
        && x.attendees[0].email === q.get("attendeeEmail") && String(x.eventType.id) === q.get("eventTypeId"));
      return Response.json({ status: "success", data });
    }
    if (u.endsWith("/v2/event-types/1")) return Response.json({ status: "success", data: { title: "X", slug: "someone-else" } });
    const b = u.match(/\/v2\/bookings\/([^/]+)$/);
    if (b) {
      const found = calBookings[decodeURIComponent(b[1])];
      return found ? Response.json({ status: "success", data: found }) : Response.json({ status: "error" }, { status: 404 });
    }
    if (u.endsWith("/v2/event-types/8118388")) return Response.json({ status: "success", data: { title: "Northern Lights Hunt", slug: "polar-ridge-northern-lights" } });
    throw new Error("unexpected fetch " + u);
  }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const today = () => new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Stockholm" }).format(new Date());

const call = (from, { token = "voicetok", ip = ELKS_IP } = {}) =>
  worker.fetch(new Request(`${ORIGIN}/voice/${token}`, {
    method: "POST", headers: { "CF-Connecting-IP": ip, "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ from, to: "+46700000099", callid: "c1", direction: "incoming" }),
  }), env);
const action = async (resp) => resp.json();

const smsReq = (body, token = "smstok") =>
  worker.fetch(new Request(`${ORIGIN}/sms`, {
    method: "POST", headers: { Authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify(body),
  }), env);

describe("voice gate", () => {
  it("unknown token -> 404", async () => {
    expect((await call(CALLER, { token: "nope" })).status).toBe(404);
  });
  it("request not from a 46elks IP -> 403", async () => {
    expect((await call(CALLER, { ip: "203.0.113.9" })).status).toBe(403);
  });
  it.each(["anonymous", "", "unknown", "0700000001", "+0123"])("hidden/invalid number %j -> reject", async (from) => {
    expect(await action(await call(from))).toEqual({ hangup: "reject" });
  });
  it("max 2 calls per number per day, then busy", async () => {
    expect(await action(await call(CALLER))).toEqual({ connect: env.SIP_URI });
    expect(await action(await call(CALLER))).toEqual({ connect: env.SIP_URI });
    expect(await action(await call(CALLER))).toEqual({ hangup: "busy" });
  });
  it("max 10 calls in total per day, then busy for a new number", async () => {
    for (let i = 0; i < LIMITS.callsTotal; i++) {
      expect(await action(await call(`+4670000${String(i).padStart(4, "0")}`))).toHaveProperty("connect");
    }
    expect(await action(await call("+46709999999"))).toEqual({ hangup: "busy" });
  });
  it("a blocked call does not count", async () => {
    await call("anonymous");
    expect([...env.COUNTERS.store.keys()]).toEqual([]);
  });
});

describe("SMS", () => {
  it("without the token -> 403, nothing sent", async () => {
    expect((await smsReq({ booking_uid: UID, caller_id: CALLER }, "wrong")).status).toBe(403);
    expect(sentSms).toEqual([]);
  });
  it("no caller id (widget/web call) -> 400, nothing sent", async () => {
    const r = await smsReq({ booking_uid: UID, caller_id: null });
    expect(r.status).toBe(400);
    expect((await r.json()).error).toMatch(/phone calls/);
    expect(sentSms).toEqual([]);
  });
  it("no booking -> no SMS", async () => {
    expect((await smsReq({ booking_uid: "doesNotExist123", caller_id: CALLER })).status).toBe(404);
    expect(sentSms).toEqual([]);
  });
  it.each([
    ["cancelled", { status: "cancelled" }],
    ["of another company's event type", { eventType: { id: 1, slug: "someone-else" } }],
    ["older than 30 minutes", { createdAt: new Date(Date.now() - MAX_BOOKING_AGE_MS - 1000).toISOString() }],
  ])("booking %s -> no SMS", async (_, over) => {
    calBookings[UID] = booking(over);
    expect((await smsReq({ booking_uid: UID, caller_id: CALLER })).ok).toBe(false);
    expect(sentSms).toEqual([]);
  });
  it("sends one SMS from PolarRidge with tour and time from Cal.com, ignoring anything else in the request", async () => {
    const r = await smsReq({ booking_uid: UID, caller_id: CALLER, tour: "Photo Hunt", start: "2026-12-05T20:00" });
    expect(r.status).toBe(200);
    expect(sentSms).toHaveLength(1);
    expect(sentSms[0].from).toBe("PolarRidge");
    expect(sentSms[0].to).toBe(CALLER);
    expect(sentSms[0].message).toBe(`Northern Lights Hunt bokad, lör 5 dec. 16:00. Kalender: ${ORIGIN}/cal/${UID}`);
    expect(sentSms[0].message).not.toMatch(/Photo Hunt|20:00|Test Guest/);
  });
  it("at most one SMS per bookingUid", async () => {
    expect((await smsReq({ booking_uid: UID, caller_id: CALLER })).status).toBe(200);
    expect((await smsReq({ booking_uid: UID, caller_id: CALLER })).status).toBe(409);
    expect(sentSms).toHaveLength(1);
  });
  it("max 2 SMS per number per day", async () => {
    for (const uid of ["uid1", "uid2", "uid3"]) calBookings[uid] = booking({ uid });
    expect((await smsReq({ booking_uid: "uid1", caller_id: CALLER })).status).toBe(200);
    expect((await smsReq({ booking_uid: "uid2", caller_id: CALLER })).status).toBe(200);
    expect((await smsReq({ booking_uid: "uid3", caller_id: CALLER })).status).toBe(429);
    expect(sentSms).toHaveLength(2);
  });
  it("max 20 SMS in total per day", async () => {
    for (let i = 0; i <= LIMITS.smsTotal; i++) calBookings[`uid${i}`] = booking({ uid: `uid${i}` });
    for (let i = 0; i < LIMITS.smsTotal; i++) {
      const caller = `+4670000${String(i).padStart(4, "0")}`;
      expect((await smsReq({ booking_uid: `uid${i}`, caller_id: caller })).status).toBe(200);
    }
    expect((await smsReq({ booking_uid: `uid${LIMITS.smsTotal}`, caller_id: "+46709999999" })).status).toBe(429);
    expect(sentSms).toHaveLength(LIMITS.smsTotal);
  });
  it("dry run passes dryrun=yes to 46elks", async () => {
    env.SMS_DRYRUN = "yes";
    await smsReq({ booking_uid: UID, caller_id: CALLER });
    expect(sentSms[0].dryrun).toBe("yes");
  });
});

describe("SMS text fits in one part", () => {
  // GSM 03.38 basic character set (3GPP TS 23.038). Å å Ä ä Ö ö Ü ü are in it.
  const GSM7 = new Set([..."@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡",
    ..."ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"]);
  it.each(["en", "sv", "de"])("%s: GSM-7 only and <= 160 chars with the longest tour name", (language) => {
    const text = smsText({ tour: "Husky Sledding Half-Day", start: "2026-12-30T08:00:00.000Z", language },
      `${ORIGIN}/cal/${UID}`);
    expect([...text].filter((c) => !GSM7.has(c))).toEqual([]);
    expect(text.length).toBeLessThanOrEqual(160);
  });
  it("unknown language falls back to English", () => {
    expect(smsText({ tour: "X", start: "2026-12-05T15:00:00.000Z", language: "fr" }, "u")).toMatch(/booked/);
  });
});

describe("no phone numbers in clear text", () => {
  it("KV keys use a salted SHA-256 hash and a 48 h TTL", async () => {
    await call(CALLER);
    await smsReq({ booking_uid: UID, caller_id: CALLER });
    const hash = await hashNumber(CALLER, env);
    expect(hash).toMatch(/^[0-9a-f]{64}$/);
    expect(hash).not.toBe(await hashNumber(CALLER, { HASH_SALT: "other" }));
    expect([...env.COUNTERS.store.keys()]).toContain(`calls:${today()}:${hash}`);
    expect([...env.COUNTERS.store.keys()]).toContain(`sms:${today()}:${hash}`);
    for (const [key, { value, ttl }] of env.COUNTERS.store) {
      expect(key + value).not.toContain("700000001");
      expect(ttl).toBe(TTL_SECONDS);
    }
  });
  it("nothing is logged", async () => {
    const spies = ["log", "info", "warn", "error", "debug"].map((m) => vi.spyOn(console, m));
    await call(CALLER);
    await smsReq({ booking_uid: UID, caller_id: CALLER });
    for (const s of spies) expect(s).not.toHaveBeenCalled();
  });
});

describe("calendar file", () => {
  it("GET /cal/<uid> returns a valid .ics with times from Cal.com and no personal data", async () => {
    const r = await worker.fetch(new Request(`${ORIGIN}/cal/${UID}`), env);
    expect(r.status).toBe(200);
    expect(r.headers.get("content-type")).toBe("text/calendar; charset=utf-8");
    const ics = await r.text();
    expect(ics).toContain("\r\nDTSTART:20261205T150000Z\r\n");
    expect(ics).toContain("\r\nDTEND:20261205T190000Z\r\n");
    expect(ics).toContain(`\r\nUID:${UID}@polarridge\r\n`);
    expect(ics).toMatch(/\r\nDTSTAMP:\d{8}T\d{6}Z\r\n/);
    expect(ics).toContain("SUMMARY:Northern Lights Hunt - Polar Ridge");
    expect(ics).not.toMatch(/Test Guest|example\.com/);
    for (const line of ics.split("\r\n")) expect(new TextEncoder().encode(line).length).toBeLessThanOrEqual(75);
  });
  it("cancelled or unknown booking -> 404", async () => {
    calBookings[UID] = booking({ status: "cancelled" });
    expect((await worker.fetch(new Request(`${ORIGIN}/cal/${UID}`), env)).status).toBe(404);
    expect((await worker.fetch(new Request(`${ORIGIN}/cal/nope`), env)).status).toBe(404);
  });
  it("escapes commas and semicolons in text", () => {
    expect(icsFor({ uid: "u", tour: "A, B; C", start: 0, end: 0 }, new Date(0))).toContain("SUMMARY:A\\, B\\; C - Polar Ridge");
  });
});

describe("allowlist", () => {
  const TESTER = "+46700000777";
  beforeEach(async () => { env.ALLOWLIST_HASHES = `deadbeef, ${await hashNumber(TESTER, env)}`; });

  it("matches by salted hash, not by number", async () => {
    expect(allowlisted(await hashNumber(TESTER, env), env)).toBe(true);
    expect(allowlisted(TESTER, env)).toBe(false);
    expect(allowlisted(await hashNumber(TESTER, { HASH_SALT: "other" }), env)).toBe(false);
    expect(allowlisted(await hashNumber(CALLER, env), env)).toBe(false);
    expect(allowlisted("x", { HASH_SALT: "salt" })).toBe(false); // no secret set
  });
  it("an allowlisted number can call more than 2 times a day", async () => {
    for (let i = 0; i < 5; i++) expect(await action(await call(TESTER))).toEqual({ connect: env.SIP_URI });
  });
  it("other numbers still get max 2 calls", async () => {
    await call(CALLER); await call(CALLER);
    expect(await action(await call(CALLER))).toEqual({ hangup: "busy" });
  });
  it("the total of 10 calls a day still applies to an allowlisted number", async () => {
    for (let i = 0; i < LIMITS.callsTotal; i++) expect(await action(await call(TESTER))).toHaveProperty("connect");
    expect(await action(await call(TESTER))).toEqual({ hangup: "busy" });
  });
  it("an allowlisted number can get more than 2 SMS a day, still one per booking", async () => {
    for (const uid of ["uid1", "uid2", "uid3", "uid4"]) {
      calBookings[uid] = booking({ uid });
      expect((await smsReq({ booking_uid: uid, caller_id: TESTER })).status).toBe(200);
    }
    expect((await smsReq({ booking_uid: "uid1", caller_id: TESTER })).status).toBe(409);
    expect(sentSms).toHaveLength(4);
  });
  it("the total of 20 SMS a day still applies to an allowlisted number", async () => {
    for (let i = 0; i <= LIMITS.smsTotal; i++) calBookings[`uid${i}`] = booking({ uid: `uid${i}` });
    for (let i = 0; i < LIMITS.smsTotal; i++) {
      expect((await smsReq({ booking_uid: `uid${i}`, caller_id: TESTER })).status).toBe(200);
    }
    expect((await smsReq({ booking_uid: `uid${LIMITS.smsTotal}`, caller_id: TESTER })).status).toBe(429);
  });
});

const post = (path, body, token = "smstok") =>
  worker.fetch(new Request(`${ORIGIN}${path}`, {
    method: "POST", headers: { Authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify(body),
  }), env);
const BOOK = { eventTypeId: 8118388, start: "2026-12-05T15:00:00.000+01:00", name: "Test Guest", language: "sv", guests: "2 adults" };
const result = async (r) => { expect(r.status).toBe(200); return r.json(); };

describe("booking", () => {
  beforeEach(() => { calBookings = {}; });

  it("without the token -> 403, no booking", async () => {
    expect((await post("/book", { ...BOOK, caller_id: CALLER }, "wrong")).status).toBe(403);
    expect(calPosts).toEqual([]);
  });
  it("phone call: BOOKED with owner+<hash>@ email, ignores the email Saga sends, and texts the caller", async () => {
    const r = await result(await post("/book", { ...BOOK, email: "guessed@example.com", caller_id: CALLER }));
    expect(r).toMatchObject({ result: "BOOKED", repeated: false, confirmation: "sms sent" });
    expect(r.message).toMatch(/^BOOKED\. .*Do not call create_booking or check_availability again/);
    const hash8 = (await hashNumber(CALLER, env)).slice(0, 8);
    expect(calPosts[0].attendee.email).toBe(`owner+${hash8}@gmail.com`);
    expect(calPosts[0].attendee.email).not.toContain("700000001");
    expect(calPosts[0].metadata).toEqual({ guests: "2 adults", channel: "phone" });
    expect(sentSms).toHaveLength(1);
    expect(sentSms[0].to).toBe(CALLER);
  });
  it("phone email is stable per number and differs between numbers", async () => {
    expect(await phoneBookingEmail(CALLER, env)).toBe(await phoneBookingEmail(CALLER, env));
    expect(await phoneBookingEmail(CALLER, env)).not.toBe(await phoneBookingEmail("+46700000002", env));
    expect(await phoneBookingEmail(CALLER, { ...env, PHONE_BOOKING_EMAIL: "" })).toBeNull();
  });
  it.each([null, "", "{{system__caller_id}}", "None"])("web (caller_id %j): NEED_EMAIL", async (caller_id) => {
    expect((await result(await post("/book", { ...BOOK, caller_id }))).result).toBe("NEED_EMAIL");
    expect(calPosts).toEqual([]);
  });
  it("web: BOOKED with the customer's email, no SMS", async () => {
    const r = await result(await post("/book", { ...BOOK, email: "guest@example.org", caller_id: "" }));
    expect(r).toMatchObject({ result: "BOOKED", confirmation: "email" });
    expect(calPosts[0].attendee.email).toBe("guest@example.org");
    expect(calPosts[0].metadata.channel).toBe("web");
    expect(sentSms).toEqual([]);
  });
  it("another company's event type -> UNKNOWN_TOUR, no booking", async () => {
    expect((await result(await post("/book", { ...BOOK, eventTypeId: 1, caller_id: CALLER }))).result).toBe("UNKNOWN_TOUR");
    expect(calPosts).toEqual([]);
  });
  it("time taken by someone else -> SLOT_TAKEN (HTTP 200, so Saga sees it), no SMS", async () => {
    const r = await result(await post("/book", { ...BOOK, start: "2026-12-24T09:00:00.000Z", caller_id: CALLER }));
    expect(r.result).toBe("SLOT_TAKEN");
    expect(r.message).toMatch(/check_availability/);
    expect(sentSms).toEqual([]);
  });
  it("other Cal.com error -> FAILED, no SMS", async () => {
    expect((await result(await post("/book", { ...BOOK, start: "2026-12-25T09:00:00.000Z", caller_id: CALLER }))).result).toBe("FAILED");
    expect(sentSms).toEqual([]);
  });
  it("no name -> NEED_NAME", async () => {
    expect((await result(await post("/book", { ...BOOK, name: " ", caller_id: CALLER }))).result).toBe("NEED_NAME");
  });
});

describe("booking twice in one call (2026-12-01: first call abandoned in ElevenLabs but it reached the Worker)", () => {
  beforeEach(() => { calBookings = {}; });

  it("same caller + tour + time again -> BOOKED with the same uid, no second booking, no second SMS", async () => {
    const first = await result(await post("/book", { ...BOOK, name: "Sven", caller_id: CALLER }));
    const again = await result(await post("/book", { ...BOOK, name: "Sven Berg", caller_id: CALLER }));
    expect(first.result).toBe("BOOKED");
    expect(again).toMatchObject({ result: "BOOKED", uid: first.uid, repeated: true, confirmation: "sms sent" });
    expect(calPosts).toHaveLength(1);
    expect(sentSms).toHaveLength(1);
  });
  it("the same start written in another time zone still matches", async () => {
    const first = await result(await post("/book", { ...BOOK, caller_id: CALLER }));
    const again = await result(await post("/book", { ...BOOK, start: "2026-12-05T14:00:00.000Z", caller_id: CALLER }));
    expect(again).toMatchObject({ result: "BOOKED", uid: first.uid, repeated: true });
  });
  it("both calls at once: Cal.com refuses the second, which then finds the first -> BOOKED", async () => {
    const [a, b] = await Promise.all([post("/book", { ...BOOK, caller_id: CALLER }), post("/book", { ...BOOK, caller_id: CALLER })]);
    const results = [await result(a), await result(b)];
    expect(results.map((r) => r.result)).toEqual(["BOOKED", "BOOKED"]);
    expect(new Set(results.map((r) => r.uid)).size).toBe(1);
    expect(sentSms).toHaveLength(1);
  });
  it("another caller, same tour and time -> SLOT_TAKEN", async () => {
    await post("/book", { ...BOOK, caller_id: CALLER });
    expect((await result(await post("/book", { ...BOOK, caller_id: "+46700000002" }))).result).toBe("SLOT_TAKEN");
  });
  it("same caller, another time -> a new booking", async () => {
    const first = await result(await post("/book", { ...BOOK, caller_id: CALLER }));
    const other = await result(await post("/book", { ...BOOK, start: "2026-12-06T15:00:00.000+01:00", caller_id: CALLER }));
    expect(other).toMatchObject({ result: "BOOKED", repeated: false });
    expect(other.uid).not.toBe(first.uid);
  });
  it("web: same email + tour + time again -> BOOKED, one booking", async () => {
    const web = { ...BOOK, email: "guest@example.org", caller_id: "" };
    const first = await result(await post("/book", web));
    expect(await result(await post("/book", web))).toMatchObject({ result: "BOOKED", uid: first.uid, repeated: true });
    expect(calPosts).toHaveLength(1);
  });
  it("looks up by attendee email and tour, upcoming only", async () => {
    await post("/book", { ...BOOK, caller_id: CALLER });
    expect(calLookups[0]).toMatchObject({ attendeeEmail: await phoneBookingEmail(CALLER, env), eventTypeId: "8118388", status: "upcoming" });
  });
});

describe("callback to the owner", () => {
  it("phone: texts the owner name, last 4 digits, full number and topic", async () => {
    const r = await result(await post("/callback", { name: "Anna", topic: "Privat tur för 15 personer", caller_id: "+46701234567" }));
    expect(r.result).toBe("CALLBACK_SENT");
    expect(sentSms).toEqual([expect.objectContaining({
      to: "+46700000555", message: "Återkoppling: Anna, ...4567 (+46701234567). Ärende: Privat tur för 15 personer" })]);
  });
  it("web: NEED_EMAIL first, then texts the email", async () => {
    expect((await result(await post("/callback", { name: "Anna", topic: "Tillgänglighet", caller_id: "" }))).result).toBe("NEED_EMAIL");
    expect(sentSms).toEqual([]);
    await post("/callback", { name: "Anna", topic: "Tillgänglighet", caller_id: "", email: "anna@example.org" });
    expect(sentSms[0].message).toBe("Återkoppling: Anna, anna@example.org. Ärende: Tillgänglighet");
  });
  it("max 5 per day, then LIMIT_REACHED", async () => {
    for (let i = 0; i < LIMITS.callbacksTotal; i++) {
      expect((await result(await post("/callback", { name: "A", topic: "B", caller_id: CALLER }))).result).toBe("CALLBACK_SENT");
    }
    expect((await result(await post("/callback", { name: "A", topic: "B", caller_id: CALLER }))).result).toBe("LIMIT_REACHED");
    expect(sentSms).toHaveLength(5);
  });
  it("without the token -> 403; without OWNER_NUMBER -> FAILED", async () => {
    expect((await post("/callback", { name: "A", topic: "B", caller_id: CALLER }, "wrong")).status).toBe(403);
    delete env.OWNER_NUMBER;
    expect((await result(await post("/callback", { name: "A", topic: "B", caller_id: CALLER }))).result).toBe("FAILED");
    expect(sentSms).toEqual([]);
  });
  it("cuts long names and topics and strips control characters", async () => {
    await post("/callback", { name: "N".repeat(100), topic: "a\nb " + "T".repeat(300), caller_id: CALLER });
    expect(sentSms[0].message.length).toBeLessThan(200);
    expect(sentSms[0].message).toContain("a b ");
  });
});
