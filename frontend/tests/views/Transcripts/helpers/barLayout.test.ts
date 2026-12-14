import { describe, it, expect } from "vitest";
import { barLayout } from "@/views/Transcripts/helpers/barLayout";

const bar = (inner: number) =>
  barLayout({ inner, lead: 310, items: 592, actions: 241, gap: 8 });

describe("barLayout", () => {
  it("keeps one row while tabs, filters and actions fit with two gaps", () => {
    expect(bar(1159)).toBe("row");
    expect(bar(1158)).toBe("rows");
  });

  it("uses two rows while the filters and the actions fit the second row", () => {
    expect(bar(841)).toBe("rows");
    expect(bar(840)).toBe("stack");
  });
});
