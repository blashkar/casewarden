import { agent } from "@/lib/agent";
import { demoUsers } from "@/lib/demo";
import { currentUser } from "@/lib/session";
import type { CaseRow, Me } from "@/lib/types";
import { formatDate } from "@/lib/labels";
import { login, logout, logoutEverywhere } from "./actions";
import { AskForm } from "./ask-form";

export const dynamic = "force-dynamic";

export default async function Home() {
  const user = await currentUser();
  if (!user) {
    const users = demoUsers();
    return (
      <section>
        <h1>Sign in</h1>
        {users.length === 0 ? (
          <p className="muted">Demo login is off. Set CW_DEMO_LOGIN=1 and generate the world (make corpus).</p>
        ) : (
          <form action={login}>
            <label htmlFor="user">Demo user (synthetic)</label>
            <select id="user" name="user">
              {users.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.name} ({u.groups.filter((g) => g !== "staff").join(", ")})
                </option>
              ))}
            </select>
            <button>Sign in</button>
          </form>
        )}
      </section>
    );
  }
  const [me, cases] = await Promise.all([agent<Me>(user, "/me"), agent<CaseRow[]>(user, "/cases")]);
  return (
    <>
      <section>
        <h1>{me.name}</h1>
        <p className="muted">Groups: {me.groups.join(", ")}</p>
        <div className="actions">
          <form action={logout}>
            <button className="secondary">Sign out</button>
          </form>
          <form action={logoutEverywhere}>
            <button className="secondary">End all my sessions</button>
          </form>
        </div>
      </section>
      <AskForm today={new Date().toISOString().slice(0, 10)} />
      <section>
        <h2>Complaint cases you can see</h2>
        {cases.length === 0 && <p className="muted">None.</p>}
        <table>
          <tbody>
            {cases.map((c) => (
              <tr key={c.id}>
                <td>
                  <a href={`/cases/${c.id}`}>Case opened {formatDate(c.opened_on)}</a>
                </td>
                <td>{c.run_id ? <a href={`/runs/${c.run_id}`}>Latest run</a> : <span className="muted">No run yet</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
