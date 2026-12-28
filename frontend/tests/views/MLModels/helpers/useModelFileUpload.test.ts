import { beforeEach, describe, expect, it, vi } from "vitest";

const { discard, upload, details, cleanups } = vi.hoisted(() => ({
  discard: vi.fn(),
  upload: vi.fn(),
  details: vi.fn(),
  cleanups: [] as (() => void)[],
}));
vi.mock("@/services/mlModels", () => ({
  discardModelUpload: discard,
  uploadModelFile: upload,
  getUploadedModelDetails: details,
}));
// The hook runs without a DOM: only which uploads it removes is tested.
vi.mock("react", () => ({
  useCallback: (fn: unknown) => fn,
  useRef: (value: unknown) => ({ current: value }),
  useState: (value: unknown) => [value, vi.fn()],
  useEffect: (effect: () => () => void) => cleanups.push(effect()),
}));

import { useModelFileUpload } from "@/views/MLModels/helpers/useModelFileUpload";

const FILE = {} as File;
const leaveForm = () => cleanups.forEach((cleanup) => cleanup());

describe("useModelFileUpload", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    cleanups.length = 0;
    upload.mockResolvedValue({ file_id: "f1", file_path: "p" });
    details.mockResolvedValue({ features: ["a"], target_variable: null, model_type: null, unreadable: [] });
  });

  it("removes an upload nothing was saved with", async () => {
    await useModelFileUpload().start(FILE, "m1", vi.fn());
    expect(details).toHaveBeenCalledWith("f1", "m1");
    leaveForm();
    expect(discard).toHaveBeenCalledExactlyOnceWith("f1");
  });

  it("removes a file the server refuses", async () => {
    details.mockRejectedValue(new Error("no names"));
    const onRead = vi.fn();
    await useModelFileUpload().start(FILE, undefined, onRead);
    expect(discard).toHaveBeenCalledExactlyOnceWith("f1");
    expect(onRead).not.toHaveBeenCalled();
  });

  it("keeps the upload when the form closes during a save", async () => {
    const form = useModelFileUpload();
    await form.start(FILE, undefined, vi.fn());
    const release = form.hold();
    leaveForm();
    expect(discard).not.toHaveBeenCalled();
    release();
    expect(discard).toHaveBeenCalledExactlyOnceWith("f1");
  });

  it("keeps the upload for a retry after a refused save", async () => {
    const form = useModelFileUpload();
    await form.start(FILE, undefined, vi.fn());
    form.hold()();
    expect(discard).not.toHaveBeenCalled();
    form.clear();
    expect(discard).toHaveBeenCalledExactlyOnceWith("f1");
  });

  it("removes the older upload when another file is chosen while it is still going up", async () => {
    let finish: (value: unknown) => void = () => {};
    upload.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    const form = useModelFileUpload();
    const first = form.start(FILE, undefined, vi.fn());
    upload.mockResolvedValueOnce({ file_id: "f2" });
    await form.start(FILE, undefined, vi.fn());
    finish({ file_id: "f1" });
    await first;
    expect(discard).toHaveBeenCalledExactlyOnceWith("f1");
  });
});
