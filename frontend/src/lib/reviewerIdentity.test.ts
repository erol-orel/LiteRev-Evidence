import { afterEach, describe, expect, it } from "vitest";
import {
  clearReviewerIdentity, legacyReviewerCode, readReviewerIdentity, reviewerCodeKey, saveReviewerIdentity,
} from "./reviewerIdentity";

afterEach(() => localStorage.clear());

describe("the reviewer identity kept per scenario", () => {
  it("keeps a code and a role for each review apart", () => {
    saveReviewerIdentity("usr-a", "R-1234", 2);
    expect(readReviewerIdentity("usr-a")).toEqual({ code: "R-1234", role: 2 });
    expect(readReviewerIdentity("usr-b")).toEqual({ code: "", role: null });
    saveReviewerIdentity("usr-b", "R-1234", 1);
    expect(readReviewerIdentity("usr-a").role).toBe(2);
    clearReviewerIdentity("usr-a");
    expect(readReviewerIdentity("usr-a")).toEqual({ code: "", role: null });
    expect(readReviewerIdentity("usr-b")).toEqual({ code: "R-1234", role: 1 });
  });

  it("never takes the old global code as registered, and offers it to type again", () => {
    localStorage.setItem("literev_reviewer_code", "R-9999");
    localStorage.setItem("literev_reviewer_role", "2");
    expect(readReviewerIdentity("usr-a")).toEqual({ code: "", role: null });
    expect(legacyReviewerCode()).toBe("R-9999");
    expect(reviewerCodeKey("usr-a")).not.toBe("literev_reviewer_code");
  });
});
