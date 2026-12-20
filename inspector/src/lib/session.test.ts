import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  SignInLimiter,
  issueToken,
  passwordMatches,
  readConfig,
  sameOrigin,
  tokenIsValid,
  type SessionConfig,
} from "./session.ts";
import { safeNextPath } from "./paths.ts";

const SECRET = "s".repeat(40);
const ENV = { AGENTMEM_INSPECTOR_PASSWORD: "correct horse", AGENTMEM_INSPECTOR_SESSION_SECRET: SECRET };

function config(overrides: Record<string, string> = {}): SessionConfig {
  const result = readConfig({ ...ENV, ...overrides });
  assert.ok(result.ok);
  return result.config;
}

describe("readConfig", () => {
  it("refuses to run without a password", () => {
    assert.equal(readConfig({ AGENTMEM_INSPECTOR_SESSION_SECRET: SECRET }).ok, false);
  });
  it("refuses a short secret", () => {
    assert.equal(readConfig({ ...ENV, AGENTMEM_INSPECTOR_SESSION_SECRET: "short" }).ok, false);
  });
  it("refuses a non-numeric limit", () => {
    assert.equal(readConfig({ ...ENV, AGENTMEM_INSPECTOR_MAX_FAILURES: "many" }).ok, false);
  });
  it("uses defaults", () => {
    assert.deepEqual(config(), {
      password: "correct horse",
      secret: SECRET,
      sessionHours: 12,
      maxFailures: 5,
      lockoutMinutes: 15,
    });
  });
});

describe("tokens", () => {
  it("accepts its own token until it expires", async () => {
    const settings = config({ AGENTMEM_INSPECTOR_SESSION_HOURS: "1" });
    const { token, expires } = await issueToken(settings, 1_000);
    assert.equal(expires, 1_000 + 3_600_000);
    assert.equal(await tokenIsValid(settings, token, 2_000), true);
    assert.equal(await tokenIsValid(settings, token, expires), false);
  });
  it("rejects a token signed with another secret", async () => {
    const { token } = await issueToken(config(), 0);
    assert.equal(await tokenIsValid(config({ AGENTMEM_INSPECTOR_SESSION_SECRET: "t".repeat(40) }), token, 1), false);
  });
  it("rejects a token whose expiry was changed", async () => {
    const { token } = await issueToken(config(), 0);
    const [version, , signature] = token.split(".");
    assert.equal(await tokenIsValid(config(), `${version}.99999999999999.${signature}`, 1), false);
  });
  it("rejects malformed tokens", async () => {
    for (const token of [undefined, "", "v1.1", "v2.9999999999999.abc", "v1.abc.def", "v1.9999999999999.!!!"]) {
      assert.equal(await tokenIsValid(config(), token, 1), false);
    }
  });
});

describe("passwordMatches", () => {
  it("matches only the configured password", async () => {
    assert.equal(await passwordMatches(config(), "correct horse"), true);
    assert.equal(await passwordMatches(config(), "correct hors"), false);
    assert.equal(await passwordMatches(config(), ""), false);
  });
});

describe("safeNextPath", () => {
  it("keeps local paths and drops everything else", () => {
    assert.equal(safeNextPath("/runs?parent=a"), "/runs?parent=a");
    for (const raw of [null, undefined, "", "https://evil.test", "//evil.test", "/\\evil.test", "runs"]) {
      assert.equal(safeNextPath(raw), "/");
    }
  });
});

describe("sameOrigin", () => {
  it("allows requests without an Origin header and same-host origins", () => {
    assert.equal(sameOrigin(null, "inspector.local:3000"), true);
    assert.equal(sameOrigin("http://inspector.local:3000", "inspector.local:3000"), true);
  });
  it("refuses other origins and unparsable ones", () => {
    assert.equal(sameOrigin("http://evil.test", "inspector.local:3000"), false);
    assert.equal(sameOrigin("not a url", "inspector.local:3000"), false);
    assert.equal(sameOrigin("http://inspector.local:3000", null), false);
  });
});

describe("SignInLimiter", () => {
  it("locks a client out after too many failures and lets it back in later", () => {
    const limiter = new SignInLimiter(
      config({ AGENTMEM_INSPECTOR_MAX_FAILURES: "3", AGENTMEM_INSPECTOR_LOCKOUT_MINUTES: "1" }),
    );
    limiter.fail("a", 0);
    limiter.fail("a", 1_000);
    assert.equal(limiter.retryAfterSeconds("a", 1_000), 0);
    limiter.fail("a", 2_000);
    assert.equal(limiter.retryAfterSeconds("a", 2_000), 60);
    assert.equal(limiter.retryAfterSeconds("b", 2_000), 0);
    assert.equal(limiter.retryAfterSeconds("a", 62_000), 0);
  });
  it("forgets failures after a successful sign-in", () => {
    const limiter = new SignInLimiter(config({ AGENTMEM_INSPECTOR_MAX_FAILURES: "2" }));
    limiter.fail("a", 0);
    limiter.succeed("a");
    limiter.fail("a", 1);
    assert.equal(limiter.retryAfterSeconds("a", 1), 0);
  });
  it("starts counting again once the window has passed", () => {
    const limiter = new SignInLimiter(
      config({ AGENTMEM_INSPECTOR_MAX_FAILURES: "2", AGENTMEM_INSPECTOR_LOCKOUT_MINUTES: "1" }),
    );
    limiter.fail("a", 0);
    limiter.fail("a", 61_000);
    assert.equal(limiter.retryAfterSeconds("a", 61_000), 0);
  });
});
