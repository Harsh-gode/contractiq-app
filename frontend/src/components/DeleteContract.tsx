import { useState } from "react";
import { api } from "../api";
import { Button } from "./ui";

/** Asks once more in place, because deleting can't be undone. */
export function DeleteContract({
  contractId,
  filename,
  onDeleted,
  onError,
}: {
  contractId: string;
  filename: string;
  onDeleted: () => void;
  onError: (message: string) => void;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);

  const remove = async () => {
    setBusy(true);
    try {
      await api.deleteContract(contractId);
      onDeleted();
    } catch (reason) {
      onError((reason as Error).message);
      setBusy(false);
      setAsking(false);
    }
  };

  if (!asking) {
    return (
      <Button aria-label={`Delete ${filename}`} onClick={() => setAsking(true)}>
        Delete
      </Button>
    );
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Button variant="danger" busy={busy} onClick={remove} autoFocus>
        Delete with all its reviews
      </Button>
      <Button disabled={busy} onClick={() => setAsking(false)}>
        Keep
      </Button>
    </span>
  );
}
