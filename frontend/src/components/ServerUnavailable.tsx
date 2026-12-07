import { Alert } from "./ui/alert";
import { Button } from "./ui/button";

export function ServerUnavailable({ retry }: { retry: () => void }) {
  return (
    <Alert variant="danger" className="m-4">
      <p>Could not reach the server. Check your connection and try again.</p>
      <Button variant="outline" onClick={retry}>Retry</Button>
    </Alert>
  );
}
