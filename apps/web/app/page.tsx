import Link from "next/link";

export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen max-w-xl flex-col justify-center gap-5 p-8">
      <h1 className="text-3xl font-semibold">Chulha &amp; Co.</h1>
      <p className="text-lg">
        Order by voice in Hinglish from a table QR code or for takeaway.
      </p>
      <div className="flex flex-wrap gap-3">
        <Link
          href="/call"
          className="inline-flex min-h-11 items-center rounded-xl bg-stone-900 px-5 text-sm font-semibold text-white hover:bg-stone-800"
        >
          Guest voice call
        </Link>
        <Link
          href="/kitchen"
          className="inline-flex min-h-11 items-center rounded-xl border border-stone-300 px-5 text-sm font-semibold text-stone-800 hover:bg-stone-100"
        >
          Staff console &amp; kitchen
        </Link>
      </div>
      <p className="text-sm text-stone-500">
        Chulha &amp; Co. is a fictional demo restaurant.{" "}
        <Link className="underline" href="/privacy">
          Your data
        </Link>
      </p>
    </main>
  );
}
