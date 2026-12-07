import React from "react";
import { errorText, downloadUrl } from "../lib/api";

/** An export link that downloads with the access key.
 *
 *  Every API route needs a key since 31 October 2026, each user its own (one key per user, the
 *  scenarios not shared), and a plain link cannot send it: the browser would download the
 *  server's 401. The link keeps its look and its address; the click fetches the file with the
 *  key and saves it under the name the server gives, and a refusal is said in its tooltip. */
export function KeyedDownloadLink({ href, className, children, fallback = "export" }: {
  href: string;
  className?: string;
  children: React.ReactNode;
  fallback?: string;
}) {
  const [error, setError] = React.useState<string | null>(null);
  return (
    <a
      href={href}
      className={className}
      title={error ?? undefined}
      onClick={(e) => {
        e.preventDefault();
        setError(null);
        downloadUrl(href, fallback).catch((err) => setError(errorText(err)));
      }}
    >
      {children}
    </a>
  );
}
