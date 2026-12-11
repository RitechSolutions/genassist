import { describe, it, expect } from "vitest";
import { barLayout } from "@/views/Transcripts/helpers/barLayout";

const bar = (inner: number) =>
  barLayout({ inner, lead: 310, items: 592, actions: 241, gap: 8 });

describe("barLayout", () => {
  it("keeps one row while tabs, filters and actions fit with two gaps", () => {
    expect(bar(1159)).toBe("row");
    expect(bar(1158)).toBe("rows");
  });

  it("uses two rows while the tabs and the actions fit row one with both grid gaps", () => {
    expect(bar(567)).toBe("rows");
    expect(bar(566)).toBe("stack");
  });
});
