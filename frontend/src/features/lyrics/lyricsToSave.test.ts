import { expect, it } from "vitest";
import { lyricsToSave } from "./lyricsToSave";

const sent = (lyrics: Parameters<typeof lyricsToSave>[0]) =>
  JSON.parse(JSON.stringify(lyricsToSave(lyrics)));

it("clears the timed lyrics when only plain words are saved", () => {
  expect(sent({ plainLyrics: "la la la" })).toEqual({
    plainLyrics: "la la la",
    syncedLyrics: "",
  });
});

it("clears the plain words when only timed lyrics are saved", () => {
  expect(sent({ syncedLyrics: "[00:01.00]la la la" })).toEqual({
    plainLyrics: "",
    syncedLyrics: "[00:01.00]la la la",
  });
});
