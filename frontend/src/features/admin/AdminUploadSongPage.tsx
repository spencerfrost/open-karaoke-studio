import React, { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import FileUpload from "@/features/songs/components/upload/FileUpload";
import { uploadFile } from "@/hooks/api/useApi";

type UploadResult = { songId: string; jobId: string; restarted: boolean };
type UploadVariables = { file: File; title: string; artist: string };

const isMp3 = (file: File) => file.name.toLowerCase().endsWith(".mp3");

/**
 * Add a song from an MP3, for the rare song that isn't on YouTube. It goes
 * through the same processing as any other song, starting at separation.
 */
const AdminUploadSongPage: React.FC = () => {
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [artist, setArtist] = useState("");

  const upload = useMutation({
    mutationFn: ({ file, title, artist }: UploadVariables) =>
      uploadFile<UploadResult>("songs/from-upload", file, { title, artist }),
    onSuccess: (result, { title }) => {
      toast.success(
        result.restarted
          ? `"${title}" had failed before. Processing it again with this file.`
          : `"${title}" added. Processing has started.`,
      );
      setFile(null);
      setTitle("");
      setArtist("");
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const wrongType = file !== null && !isMp3(file);
  const canSubmit =
    file !== null &&
    !wrongType &&
    title.trim() !== "" &&
    artist.trim() !== "" &&
    !upload.isPending;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!file || !canSubmit) return;
    upload.mutate({ file, title: title.trim(), artist: artist.trim() });
  };

  return (
    <form onSubmit={handleSubmit} className="max-w-xl space-y-5">
      <p className="text-sm text-muted-foreground">
        For a song you can&apos;t find on YouTube. Upload an MP3 and it goes
        through the same processing as any other song. Follow it in{" "}
        <Link to="/admin/jobs" className="underline underline-offset-2">
          Background jobs
        </Link>
        .
      </p>

      <div className="space-y-2">
        <Label>MP3 file</Label>
        <FileUpload value={file} onChange={setFile} accept="audio/mpeg" />
        {wrongType && (
          <p className="text-sm text-destructive">The file must be an MP3.</p>
        )}
      </div>

      <div className="space-y-2">
        <Label htmlFor="upload-title">Song title</Label>
        <Input
          id="upload-title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="upload-artist">Artist</Label>
        <Input
          id="upload-artist"
          value={artist}
          onChange={(e) => setArtist(e.target.value)}
        />
      </div>

      <Button type="submit" disabled={!canSubmit}>
        {upload.isPending ? "Uploading..." : "Add song"}
      </Button>
    </form>
  );
};

export default AdminUploadSongPage;
