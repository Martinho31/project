import { login } from "./actions";

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ error?: string }>;
}) {
  const { error } = await searchParams;

  return (
    <main style={{ maxWidth: 360, margin: "80px auto", padding: "0 16px" }}>
      <h1>Sign in</h1>
      {error && <p style={{ color: "crimson" }}>{error}</p>}
      <form action={login}>
        <label>
          Email
          <input name="email" type="email" required style={{ display: "block", width: "100%", marginBottom: 12 }} />
        </label>
        <label>
          Password
          <input name="password" type="password" required style={{ display: "block", width: "100%", marginBottom: 12 }} />
        </label>
        <button type="submit">Sign in</button>
      </form>
    </main>
  );
}
