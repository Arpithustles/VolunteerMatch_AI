import { ExternalLink, MapPin } from "lucide-react";

export default function GoogleMapPreview({ location }: { location?: string | null }) {
  const place = location?.trim();
  if (!place) return null;

  const query = encodeURIComponent(place);
  return (
    <div className="overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700">
      <iframe
        title={`Map showing ${place}`}
        src={`https://maps.google.com/maps?q=${query}&output=embed`}
        loading="lazy"
        referrerPolicy="no-referrer-when-downgrade"
        className="h-52 w-full border-0"
      />
      <a
        href={`https://www.google.com/maps/search/?api=1&query=${query}`}
        target="_blank"
        rel="noreferrer"
        className="flex items-center justify-between gap-2 px-3.5 py-3 text-sm font-semibold text-emerald-700 hover:bg-emerald-50 dark:text-emerald-400 dark:hover:bg-slate-800"
      >
        <span className="inline-flex items-center gap-2">
          <MapPin className="h-4 w-4" /> Open in Google Maps
        </span>
        <ExternalLink className="h-4 w-4" />
      </a>
    </div>
  );
}
