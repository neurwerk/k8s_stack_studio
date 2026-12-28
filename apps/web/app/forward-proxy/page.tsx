"use client";

import { useTranslations } from "next-intl";
import { Check, ChevronDown, Code2, Copy, Globe2, Puzzle } from "lucide-react";
import { useEffect, useState } from "react";
import { fetchGateway, fetchGatewayTrust } from "@/lib/api/gateway";
import type { GatewayView, TrustManifest } from "@/lib/api/gateway";
import { useVerifiedSession } from "@/lib/auth/session-context";

type Platform = "windows" | "macos" | "linux";
type WindowsMode = "gui" | "powershell";
type MacMode = "gui" | "terminal";
type LinuxDistribution = "debian" | "fedora";
type Application = "firefox" | "opencode" | "cline";


function forwardProxyOrigins(view: GatewayView | null) {
  const https = new Set<string>();
  let copilot: string | null = null;
  let privateOrigin: string | null = null;
  if (!view) return { https: [], copilot, privateOrigin };
  const groups = [
    "self-hosted-api-providers", "external-api-providers", "external-subscription-providers", "mcp-servers",
  ] as const;
  for (const group of groups) {
    for (const route of view.catalog[group].flatMap((entry) => entry.routes)) {
      if (route.entry_mode !== "forward_proxy" || !URL.canParse(route.url)) continue;
      const url = new URL(route.url);
      if (url.username || url.password) continue;
      if (route.id === "copilot-forward-proxy") {
        if (group === "external-subscription-providers" && url.protocol === "http:" && url.port === "3128") copilot = url.origin;
      } else if (url.protocol === "https:") {
        https.add(url.origin);
      } else if (route.id === "forward-proxy" && group !== "mcp-servers" && url.protocol === "http:" && url.port === "3128") {
        privateOrigin = url.origin;
      }
    }
  }
  return { https: [...https], copilot, privateOrigin };
}

function Command({ command }: { command: string }) {
  const t = useTranslations("proxy");
  const [copied, setCopied] = useState(false);

  return <div className="relative overflow-hidden rounded-lg bg-neutral text-neutral-content">
    <button type="button" className="btn btn-ghost btn-xs absolute right-2 top-2 z-10 gap-1.5 text-neutral-content hover:bg-white/15 hover:text-white" onClick={() => {
      void navigator.clipboard.writeText(command).then(() => { setCopied(true); }).catch(() => { setCopied(false); });
    }}>
      {copied ? <Check className="h-3.5 w-3.5" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
      {copied ? t("copied") : t("copy")}
    </button>
    <pre className="overflow-x-auto p-4 pr-24 font-mono text-xs leading-relaxed"><code>{command}</code></pre>
  </div>;
}

export default function ForwardProxyPage() {
  const t = useTranslations("proxy");
  const platforms: { id: Platform; label: string }[] = [
    { id: "windows", label: t("windows") },
    { id: "macos", label: "macOS" },
    { id: "linux", label: "Linux" },
  ];
  const session = useVerifiedSession();
  const { gateway_trust_available } = session;
  const [manifest, setManifest] = useState<TrustManifest | null>(null);
  const [gateway, setGateway] = useState<GatewayView | null>(null);
  const [gatewayLoaded, setGatewayLoaded] = useState(false);
  const [loading, setLoading] = useState(gateway_trust_available !== false);
  const [platform, setPlatform] = useState<Platform>("windows");
  const [windowsMode, setWindowsMode] = useState<WindowsMode>("gui");
  const [macMode, setMacMode] = useState<MacMode>("gui");
  const [linuxDistribution, setLinuxDistribution] = useState<LinuxDistribution>("debian");
  const [selected, setSelected] = useState<string | null>(null);
  const [expandedApp, setExpandedApp] = useState<Application | null>("opencode");
  const [selectedProxy, setSelectedProxy] = useState<string | null>(null);

  useEffect(() => {
    if (gateway_trust_available === false) return;
    const controller = new AbortController();
    fetchGatewayTrust(controller.signal)
      .then((value) => { setManifest(value); })
      .catch(() => { if (!controller.signal.aborted) setManifest(null); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => { controller.abort(); };
  }, [gateway_trust_available]);

  useEffect(() => {
    const controller = new AbortController();
    fetchGateway(false, controller.signal)
      .then((value) => { setGateway(value); })
      .catch(() => { if (!controller.signal.aborted) setGateway(null); })
      .finally(() => { if (!controller.signal.aborted) setGatewayLoaded(true); });
    return () => { controller.abort(); };
  }, [session]);

  const current = manifest?.versions.find((item) => item.version === manifest.current_version);
  const certificate = current?.certificates.find((item) => item.fingerprint_sha256 === selected) ?? current?.certificates[0];
  const stamp = certificate ? new Date(certificate.not_before).toISOString().slice(0, 10).replaceAll("-", "") : "";
  const name = certificate ? `neurwerk-root-${stamp}-${certificate.fingerprint_sha256.slice(0, 8)}` : "";
  const file = `${name}.cer`;
  const linuxFile = `${name}.crt`;
  const certificatePath = certificate ? `/api/gateway/trust/certificates/${encodeURIComponent(certificate.fingerprint_sha256)}.cer` : "";
  const downloadUrl = certificate && typeof window !== "undefined" ? new URL(certificatePath, window.location.origin).toString() : "";
  const windowsPath = `Join-Path $env:USERPROFILE 'Downloads\\${file}'`;
  const unixPath = `"$HOME/Downloads/${file}"`;
  const curl = platform === "windows"
    ? `curl.exe --fail --location --output "$env:USERPROFILE\\Downloads\\${file}" "${downloadUrl}"`
    : `curl --fail --location --output ${unixPath} "${downloadUrl}"`;

  const verify = platform === "windows"
    ? `$cert = ${windowsPath}\n(Get-FileHash -Algorithm SHA256 $cert).Hash`
    : platform === "macos" ? `shasum -a 256 ${unixPath}` : `sha256sum ${unixPath}`;
  const install = platform === "windows"
    ? `$cert = ${windowsPath}\nImport-Certificate -FilePath $cert -CertStoreLocation Cert:\\LocalMachine\\Root`
    : `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ${unixPath}`;
  const linuxInstall = `openssl x509 -inform DER -in ${unixPath} -out "$HOME/Downloads/${linuxFile}"\n${linuxDistribution === "debian"
    ? `sudo install -m 0644 "$HOME/Downloads/${linuxFile}" /usr/local/share/ca-certificates/${linuxFile}\nsudo update-ca-certificates`
    : `sudo install -m 0644 "$HOME/Downloads/${linuxFile}" /etc/pki/ca-trust/source/anchors/${linuxFile}\nsudo update-ca-trust extract`}`;
  const { https: proxyOrigins, copilot: copilotOrigin, privateOrigin } = forwardProxyOrigins(gateway);
  const proxyOrigin = selectedProxy && proxyOrigins.includes(selectedProxy) ? selectedProxy : proxyOrigins[0];

  const rich = {
    b: (text: React.ReactNode) => <strong>{text}</strong>,
    file: (text: React.ReactNode) => <span className="font-mono break-all">{text}</span>,
    code: (text: React.ReactNode) => <code>{text}</code>,
    key: (text: React.ReactNode) => <a className="link link-primary" href="/api-keys">{text}</a>,
    endpoints: (text: React.ReactNode) => <a className="link link-primary" href="/documentation/developers/endpoints">{text}</a>,
  };
  return <main className="mx-auto max-w-4xl space-y-6 p-4 sm:p-6">
    <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
    {!certificate || !current ? <p role="status" className="text-sm text-muted-foreground">
      {loading ? t("loading") : t("unavailable")}
    </p> : <>
      <section className="card space-y-4 border border-border bg-card p-4 sm:p-6" aria-labelledby="install-heading">
        <h2 id="install-heading" className="text-lg font-semibold">{t("installHeading")}</h2>
        <div role="tablist" aria-label={t("os")} className="tabs tabs-border flex-wrap">
          {platforms.map((item) => <button key={item.id} type="button" role="tab" id={`tab-${item.id}`}
            aria-controls="installation-commands" aria-selected={platform === item.id}
            className={`tab ${platform === item.id ? "tab-active" : ""}`} onClick={() => { setPlatform(item.id); }}>
            {item.label}
          </button>)}
        </div>
        <div id="installation-commands" role="tabpanel" aria-labelledby={`tab-${platform}`} className="space-y-4">
          {current.certificates.length > 1 && <div className="space-y-2">
            <p className="text-sm font-medium">{t("choose")}</p>
            <div className="flex flex-wrap gap-2">
              {current.certificates.map((root) => <button key={root.fingerprint_sha256} type="button"
                className={`btn btn-sm ${root.fingerprint_sha256 === certificate.fingerprint_sha256 ? "btn-primary" : "btn-outline"}`}
                aria-pressed={root.fingerprint_sha256 === certificate.fingerprint_sha256}
                onClick={() => { setSelected(root.fingerprint_sha256); }}>
                {root.state === "active" ? t("current") : t("other")}
              </button>)}
            </div>
          </div>}
          <section className="space-y-3 rounded-lg border border-border p-4" aria-labelledby="download-step">
            <h3 id="download-step" className="text-base font-semibold">{t("downloadStep")}</h3>
            <a className="link link-primary text-sm" href={certificatePath}>{t("download")}</a>
            <p className="pt-2 text-sm leading-relaxed">{platform === "windows" ? t("curlPs") : t("curlTerminal")}</p>
            <Command key={`${platform}-${file}-curl`} command={curl} />
          </section>
          <section className="space-y-3 rounded-lg border border-border p-4" aria-labelledby="verify-step">
            <h3 id="verify-step" className="text-base font-semibold">{t("verify")}</h3>
            <Command key={`${platform}-${file}-verify`} command={verify} />
            <p className="text-sm leading-relaxed">{t("match")}</p>
            <p className="break-all font-mono text-xs">{certificate.fingerprint_sha256}</p>
          </section>
          <section className="space-y-3 rounded-lg border border-border p-4" aria-labelledby="install-step">
            <h3 id="install-step" className="text-base font-semibold">{t("install")}</h3>
            {platform === "windows" ? <>
              <div className="join" aria-label={t("windowsMethod")}>
                <button type="button" className={`btn btn-sm join-item ${windowsMode === "gui" ? "btn-primary" : "btn-outline"}`}
                  aria-pressed={windowsMode === "gui"} onClick={() => { setWindowsMode("gui"); }}>{t("windowsGui")}</button>
                <button type="button" className={`btn btn-sm join-item ${windowsMode === "powershell" ? "btn-primary" : "btn-outline"}`}
                  aria-pressed={windowsMode === "powershell"} onClick={() => { setWindowsMode("powershell"); }}>PowerShell</button>
              </div>
              {windowsMode === "gui" ? <ol className="list-decimal space-y-2 pl-5 text-sm leading-relaxed">
                <li>{t.rich("openFile", { ...rich, name: file })}</li>
                <li>{t.rich("localMachine", rich)}</li>
                <li>{t.rich("selectStore", rich)}</li>
                <li>{t.rich("finish", rich)}</li>
              </ol> : <>
                <p className="text-sm text-muted-foreground">{t("runPs")}</p>
                <Command key={`${file}-install`} command={install} />
              </>}
            </> : platform === "macos" ? <>
              <div className="join" aria-label={t("macMethod")}>
                <button type="button" className={`btn btn-sm join-item ${macMode === "gui" ? "btn-primary" : "btn-outline"}`}
                  aria-pressed={macMode === "gui"} onClick={() => { setMacMode("gui"); }}>{t("keychain")}</button>
                <button type="button" className={`btn btn-sm join-item ${macMode === "terminal" ? "btn-primary" : "btn-outline"}`}
                  aria-pressed={macMode === "terminal"} onClick={() => { setMacMode("terminal"); }}>Terminal</button>
              </div>
              {macMode === "gui" ? <ol className="list-decimal space-y-2 pl-5 text-sm leading-relaxed">
                <li>{t.rich("macImport", { ...rich, name: file })}</li>
                <li>{t.rich("macTrust", rich)}</li>
                <li>{t("close")}</li>
              </ol> : <Command key={`${file}-mac-install`} command={install} />}
            </> : <>
              <div className="join" aria-label={t("distro")}>
                <button type="button" className={`btn btn-sm join-item ${linuxDistribution === "debian" ? "btn-primary" : "btn-outline"}`}
                  aria-pressed={linuxDistribution === "debian"} onClick={() => { setLinuxDistribution("debian"); }}>Debian / Ubuntu</button>
                <button type="button" className={`btn btn-sm join-item ${linuxDistribution === "fedora" ? "btn-primary" : "btn-outline"}`}
                  aria-pressed={linuxDistribution === "fedora"} onClick={() => { setLinuxDistribution("fedora"); }}>Fedora / RHEL</button>
              </div>
              <Command key={`${linuxDistribution}-${file}-install`} command={linuxInstall} />
            </>}
          </section>
        </div>
      </section>
      <section className="card space-y-4 border border-border bg-card p-4 sm:p-6" aria-labelledby="applications-heading">
        <h2 id="applications-heading" className="text-lg font-semibold">{t("apps")}</h2>
        {privateOrigin &&
          <p className="break-all text-sm">{t.rich("privateProxy", { ...rich, address: privateOrigin })}</p>}
        {copilotOrigin && <section className="space-y-2 rounded-lg border border-border p-4" aria-labelledby="copilot-heading">
          <h3 id="copilot-heading" className="font-semibold">GitHub Copilot</h3>
          {copilotOrigin !== privateOrigin &&
            <p className="break-all text-sm">{t.rich("privateProxy", { ...rich, address: copilotOrigin })}</p>}
          <p className="text-sm leading-relaxed">{t.rich("copilot", rich)}</p>
        </section>}
        <div className="space-y-3">
          {([
            ["opencode", "OpenCode", Code2],
            ["firefox", "Firefox", Globe2],
            ["cline", "Cline", Puzzle],
          ] as const).map(([id, label, Icon]) => <div key={id} className="overflow-hidden rounded-lg border border-border">
            <h3>
              <button type="button" aria-expanded={expandedApp === id} aria-controls={`${id}-instructions`}
                onClick={() => { setExpandedApp(expandedApp === id ? null : id); }}
                className="flex w-full items-center justify-between gap-3 p-4 text-left text-sm transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-primary">
                <span className="flex items-center gap-3 font-medium"><Icon className="h-5 w-5 text-primary" aria-hidden="true" />{label}</span>
                <span className="flex items-center gap-2">
                  {id !== "opencode" && <span className="badge badge-outline">{t("soon")}</span>}
                  <ChevronDown className={`h-4 w-4 text-muted-foreground transition-transform ${expandedApp === id ? "rotate-180" : ""}`} aria-hidden="true" />
                </span>
              </button>
            </h3>
            <div id={`${id}-instructions`} hidden={expandedApp !== id} className="space-y-4 border-t border-border p-4">
              {id === "opencode" ? <>
                <section className="space-y-3 rounded-lg border border-border p-4">
                  <h4 className="text-base font-semibold">{t("getKey")}</h4>
                  <p className="text-sm leading-relaxed">{t.rich("access", rich)}</p>
                </section>
                <section className="space-y-3 rounded-lg border border-border p-4">
                  <h4 className="text-base font-semibold">{t("setProxy")}</h4>
                  {proxyOrigins.length > 1 && <label className="block space-y-1 text-sm">
                    <span className="font-medium">{t("address")}</span>
                    <select className="select select-bordered w-full" value={proxyOrigin} onChange={(event) => { setSelectedProxy(event.target.value); }}>
                      {proxyOrigins.map((origin) => <option key={origin} value={origin}>{origin}</option>)}
                    </select>
                  </label>}
                  {proxyOrigin ? <>
                    {proxyOrigins.length === 1 && <p className="break-all text-sm">{t.rich("proxyAddress", { ...rich, address: proxyOrigin })}</p>}
                    <p className="text-sm leading-relaxed">{t.rich("replace", { ...rich, placeholder: "<URL-encoded-key>" })}</p>
                    <Command key={proxyOrigin} command={`opencode service set env HTTPS_PROXY 'https://user:<URL-encoded-key>@${new URL(proxyOrigin).host}'\nopencode service set env NO_PROXY localhost,127.0.0.1,::1`} />
                  </> : <p role="status" className="text-sm">{gatewayLoaded
                    ? <>{t.rich("noProxy", rich)}</>
                    : t("loadingProxy")}</p>}
                </section>
                {proxyOrigin && <section className="space-y-3 rounded-lg border border-border p-4">
                  <h4 className="text-base font-semibold">{t("start")}</h4>
                  <Command command="opencode service start" />
                </section>}
              </> : <p className="text-sm">{t("soonText")}</p>}
            </div>
          </div>)}
        </div>
      </section>
    </>}
  </main>;
}
