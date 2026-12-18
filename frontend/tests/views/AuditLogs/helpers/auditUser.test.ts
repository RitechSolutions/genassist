/**
 * An audit row written by a background job names no user.
 */
import { describe, it, expect } from "vitest";
import { auditUserLabel } from "@/views/AuditLogs/helpers/auditUser";

const users = [
  { id: "00000000-0000-4000-8000-000000000001", username: "ana" },
  { id: "00000000-0000-4000-8000-000000000002", username: "ben" },
];

describe("auditUserLabel", () => {
  it("names the user who made the change", () => {
    expect(auditUserLabel("00000000-0000-4000-8000-000000000002", users)).toBe("ben");
  });

  it("says Background job when no user is recorded", () => {
    expect(auditUserLabel(null, users)).toBe("Background job");
    expect(auditUserLabel(undefined, users)).toBe("Background job");
    expect(auditUserLabel("", users)).toBe("Background job");
  });

  it("keeps Unknown User for a user it can't find", () => {
    expect(auditUserLabel("00000000-0000-4000-8000-000000000009", users)).toBe("Unknown User");
    expect(auditUserLabel("00000000-0000-4000-8000-000000000001", [])).toBe("Unknown User");
  });
});
