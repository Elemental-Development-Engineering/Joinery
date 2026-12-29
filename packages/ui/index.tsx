import { useRef, useState, type ReactNode } from "react";

export function Shell({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <main className="joinery">
      <h1>{title}</h1>
      {children}
    </main>
  );
}

export function IdentityForm({
  setup = false,
  submit,
}: {
  setup?: boolean;
  submit: (data: FormData) => void;
}) {
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        form.reset();
        submit(data);
      }}
    >
      {setup && (
        <>
          <label>
            Setup code
            <input required autoComplete="one-time-code" name="setup_code" />
          </label>
          <label>
            Display name
            <input required maxLength={120} name="display_name" />
          </label>
        </>
      )}
      <label>
        Username
        <input required name="username" autoComplete="username" />
      </label>
      <label>
        Password
        <input
          required
          type="password"
          name="password"
          minLength={setup ? 12 : 1}
          autoComplete={setup ? "new-password" : "current-password"}
        />
      </label>
      <button>{setup ? "Claim owner" : "Sign in"}</button>
    </form>
  );
}

export function TokenWizard({
  scopes,
  issue,
}: {
  scopes: string[];
  issue: (selected: string[]) => Promise<string>;
}) {
  const [pending, setPending] = useState(false);
  const [token, setToken] = useState("");
  const [error, setError] = useState(false);
  if (token)
    return (
      <section>
        <p role="status">Copy this credential now. It is shown once.</p>
        <label>
          Credential
          <input
            readOnly
            value={token}
            autoComplete="off"
            onFocus={(e) => e.target.select()}
          />
        </label>
        <button onClick={() => setToken("")}>Dismiss credential</button>
      </section>
    );
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        if (pending) return;
        const selected = new FormData(e.currentTarget)
          .getAll("scope")
          .map(String);
        setPending(true);
        setError(false);
        try {
          setToken(await issue(selected));
        } catch {
          setError(true);
        } finally {
          setPending(false);
        }
      }}
    >
      <fieldset disabled={pending}>
        <legend>Grant agent permissions</legend>
        {scopes.map((s) => (
          <label key={s}>
            <input name="scope" value={s} type="checkbox" />
            {s}
          </label>
        ))}
        <button>Issue credential</button>
      </fieldset>
      {error && <p role="alert">Could not issue credential.</p>}
    </form>
  );
}

export function ReviewDiff({
  before,
  after,
  decide,
}: {
  before: string;
  after: string;
  decide: (approved: boolean) => void;
}) {
  return (
    <section>
      <h2>Review change</h2>
      <h3>Current</h3>
      <pre>{before}</pre>
      <h3>Proposed</h3>
      <pre>{after}</pre>
      <button type="button" onClick={() => decide(true)}>
        Approve
      </button>
      <button type="button" onClick={() => decide(false)}>
        Reject
      </button>
    </section>
  );
}

export function JobStatus({ state }: { state: string }) {
  return <p role="status">Job status · {state}</p>;
}

export function Provenance({ source }: { source: string }) {
  return <span className="source">Source · {source}</span>;
}

export function ImageUpload({ upload }: { upload: (file: File) => void }) {
  const [error, setError] = useState(false);
  return (
    <div>
      <label>
        Add image
        <input
          type="file"
          accept="image/jpeg,image/png,image/webp"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (!file) return;
            setError(file.size > 15 * 1024 ** 2);
            if (file.size <= 15 * 1024 ** 2) upload(file);
          }}
        />
      </label>
      {error && <p role="alert">Choose an image up to 15 MiB.</p>}
    </div>
  );
}

export function Lightbox({ image, alt }: { image: Blob; alt: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [src, setSrc] = useState("");
  return (
    <>
      <button
        type="button"
        onClick={() => {
          if (!image.type.match(/^image\/(jpeg|png|webp)$/)) return;
          setSrc(URL.createObjectURL(image));
          dialog.current?.showModal();
        }}
      >
        View {alt}
      </button>
      <dialog
        ref={dialog}
        aria-label={alt}
        onClose={() => {
          URL.revokeObjectURL(src);
          setSrc("");
        }}
      >
        <form method="dialog">
          <button>Close image</button>
        </form>
        {src && <img src={src} alt={alt} />}
      </dialog>
    </>
  );
}
