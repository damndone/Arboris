import { renderHook, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { fetchRunDetail } from "../api";
import { runDetailFixture } from "../apiFixtures";
import { useFailureReasons } from "./useFailureReasons";

vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), fetchRunDetail: vi.fn() }));

const failed = runDetailFixture({ status: "failed", errors: { issues: [{ severity: "BLOCKER", code: "X", message: "Not full rank." }] } as never });

it("reads a finished run once, and reads one that was still running again", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValueOnce(runDetailFixture({ status: "running" })).mockResolvedValue(failed);
  const first = renderHook(() => useFailureReasons("/p", ["a"]));
  await waitFor(() => expect(fetchRunDetail).toHaveBeenCalledTimes(1));
  expect(first.result.current("a")).toBeNull();
  first.unmount();
  const second = renderHook(() => useFailureReasons("/p", ["a"]));
  await waitFor(() => expect(second.result.current("a")).toEqual({ short: "Not full rank.", full: "Not full rank." }));
  second.unmount();
  renderHook(() => useFailureReasons("/p", ["a"]));
  expect(fetchRunDetail).toHaveBeenCalledTimes(2);
});
