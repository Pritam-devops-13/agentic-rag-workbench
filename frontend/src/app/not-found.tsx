import { Compass } from "lucide-react";
import Link from "next/link";

export const metadata = { title: "Page not found" };

export default function NotFound() {
  return (
    <div className="auth-screen">
      <div className="auth-card">
        <span className="auth-card-icon"><Compass /></span>
        <h1>That page does not exist</h1>
        <p>The address may be mistyped, or the page may have moved.</p>
        <Link className="button button--primary" href="/app">Go to the workspace</Link>
      </div>
    </div>
  );
}
