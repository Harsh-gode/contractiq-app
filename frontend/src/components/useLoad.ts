import { useCallback, useEffect, useState } from "react";
import { ApiError } from "../api";

/** Load data when `load` changes. Keeps the last good data while reloading. */
export function useLoad<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [version, setVersion] = useState(0);
  const [settled, setSettled] = useState(0); // rises when a request ends, whatever its result

  useEffect(() => {
    let current = true;
    load()
      .then(
        (value) => {
          if (!current) return;
          setData(value);
          setError(null);
        },
        (reason: Error) => {
          if (!current) return;
          setError(reason instanceof ApiError ? reason : new ApiError(reason.message, 0));
        },
      )
      .finally(() => current && setSettled((n) => n + 1));
    return () => {
      current = false;
    };
  }, [load, version]);

  const reload = useCallback(() => setVersion((v) => v + 1), []);
  return { data, error, reload, settled };
}
