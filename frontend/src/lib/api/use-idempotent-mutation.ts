import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { SubmissionKey } from "./client";

type Headers = ReturnType<SubmissionKey["for"]>;

export function useIdempotentMutation<Failure>(describe: (error: unknown) => Failure, onDone?: () => void) {
  const [keys] = useState(() => new SubmissionKey());
  const mutation = useMutation<void, Failure, () => Promise<void>>({
    mutationFn: (execute) => execute(),
    retry: false,
    networkMode: "always",
    gcTime: 0,
  });

  async function save<T>(payload: unknown, write: (headers: Headers) => Promise<T>, failure: (error: unknown) => Failure | Promise<Failure> = describe): Promise<T | null> {
    const headers = keys.for(payload);
    let result: T | null = null;
    try {
      await mutation.mutateAsync(async () => {
        try {
          result = await write(headers);
          keys.reset();
        } catch (error) {
          throw await failure(error);
        }
      });
    } catch {
      return null;
    }
    onDone?.();
    return result;
  }
  return { save, status: mutation.status, busy: mutation.isPending, failure: mutation.error, clear: mutation.reset };
}
