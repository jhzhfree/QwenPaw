import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { authApi } from "../../api/modules/auth";
import LoginPage from ".";

const navigate = vi.fn();
const changeLanguage = vi.fn();
const searchParams = new URLSearchParams();

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: {
      language: "en",
      resolvedLanguage: "en",
      changeLanguage,
    },
  }),
}));

vi.mock("react-router-dom", () => ({
  useNavigate: () => navigate,
  useSearchParams: () => [searchParams],
}));

vi.mock("../../api/modules/auth", () => ({
  authApi: {
    getStatus: vi.fn(),
    login: vi.fn(),
    register: vi.fn(),
    finishOidc: vi.fn(),
  },
}));

vi.mock("../../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));

vi.mock("../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: {
      error: vi.fn(),
      info: vi.fn(),
      success: vi.fn(),
    },
  }),
}));

async function acceptHubTerms() {
  const agree = await screen.findByRole("button", {
    name: "login.hubTermsAgree",
  });
  expect(agree).toBeDisabled();
  const terms = screen.getByText("login.hubTermsLead").parentElement!;
  Object.defineProperties(terms, {
    scrollHeight: { configurable: true, value: 1000 },
    clientHeight: { configurable: true, value: 400 },
    scrollTop: { configurable: true, value: 600 },
  });
  fireEvent.scroll(terms);
  expect(agree).toBeEnabled();
  fireEvent.click(agree);
}

describe("LoginPage", () => {
  const originalLocation = Object.getOwnPropertyDescriptor(window, "location")!;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    searchParams.delete("auth_source");
    searchParams.delete("sso");
    searchParams.delete("redirect");
  });
  afterEach(() => Object.defineProperty(window, "location", originalLocation));

  const ssoStatus = {
    enabled: true,
    has_users: true,
    mode: "hub" as const,
    auth_sources: ["ad" as const],
    oidc: {
      start_url: "https://company.example.test/office/api/auth/oidc/start",
      password_login_enabled: false,
    },
  };

  it("offers enterprise sign-in after consent and hides the password form when required", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue(ssoStatus);
    const assign = vi.fn();
    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        pathname: "/office/login",
        origin: "https://company.example.test",
        assign,
      },
    });
    searchParams.set("redirect", "/hub?section=users#employee");
    render(<LoginPage />);
    const login = await screen.findByRole("button", {
      name: "login.oidcSignIn",
    });
    expect(screen.queryByLabelText("login.domainPassword")).toBeNull();
    fireEvent.click(login);
    expect(assign).not.toHaveBeenCalled();
    await acceptHubTerms();
    expect(assign).toHaveBeenCalledWith(
      "https://company.example.test/office/api/auth/oidc/start?redirect=%2Fhub%3Fsection%3Dusers%23employee",
    );
    expect(authApi.login).not.toHaveBeenCalled();
  });

  it("exchanges only once and navigates to the original destination", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue(ssoStatus);
    vi.mocked(authApi.finishOidc).mockResolvedValue({
      token: "hub-sso-token",
      username: "alice",
      redirect: "/hub?section=enterprise",
    });
    searchParams.set("sso", "complete");
    render(
      <StrictMode>
        <LoginPage />
      </StrictMode>,
    );
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith("/hub?section=enterprise", {
        replace: true,
      }),
    );
    expect(authApi.finishOidc).toHaveBeenCalledOnce();
    expect(localStorage.getItem("qwenpaw_auth_token")).toBe("hub-sso-token");
  });

  it("reports an expired handoff and leaves the AD password fallback available", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue({
      ...ssoStatus,
      oidc: { ...ssoStatus.oidc, password_login_enabled: true },
    });
    vi.mocked(authApi.finishOidc).mockRejectedValue(new Error("Expired"));
    searchParams.set("sso", "complete");
    render(<LoginPage />);
    expect(await screen.findByText("login.oidcFailed")).toBeInTheDocument();
    expect(screen.getByLabelText("login.domainPassword")).toBeInTheDocument();
    expect(localStorage.getItem("qwenpaw_auth_token")).toBeNull();
  });

  it("shows provider outages without trying to exchange a ticket", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue(ssoStatus);
    searchParams.set("sso", "unavailable");
    render(<LoginPage />);
    expect(
      await screen.findByText("login.oidcUnavailable"),
    ).toBeInTheDocument();
    expect(authApi.finishOidc).not.toHaveBeenCalled();
  });

  it("resumes login after accepting terms in Hub mode", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: true,
      mode: "hub",
    });
    vi.mocked(authApi.login).mockResolvedValue({
      token: "hub-token",
      username: "ray",
    });

    render(<LoginPage />);

    expect(
      await screen.findByText("login.hubDisclaimerTitle"),
    ).toBeInTheDocument();
    expect(screen.getByText("login.hubDisclaimerPoint1")).toBeInTheDocument();
    expect(screen.getByText("login.hubDisclaimerPoint2")).toBeInTheDocument();
    expect(screen.getByText("login.hubDisclaimerPoint3")).toBeInTheDocument();
    const languageSwitcher = screen.getByRole("button", {
      name: "login.switchLanguage",
    });
    expect(languageSwitcher).toHaveTextContent("简体中文");
    fireEvent.click(languageSwitcher);
    expect(changeLanguage).toHaveBeenCalledWith("zh");
    expect(localStorage.getItem("language")).toBe("zh");
    const disclaimer = screen.getByText("login.hubDisclaimerTitle")
      .parentElement?.parentElement;
    expect(disclaimer?.querySelector("a")).toBeNull();
    expect(
      screen.getByRole("navigation", { name: "login.hubLinks" }),
    ).toContainElement(screen.getByRole("link", { name: /GitHub/ }));
    const submit = screen.getByRole("button", { name: "login.submit" });
    expect(submit).toBeEnabled();

    fireEvent.change(screen.getByPlaceholderText("login.usernamePlaceholder"), {
      target: { value: "ray" },
    });
    fireEvent.change(screen.getByPlaceholderText("login.passwordPlaceholder"), {
      target: { value: "password" },
    });
    fireEvent.click(submit);

    expect(authApi.login).not.toHaveBeenCalled();
    await acceptHubTerms();

    await waitFor(() =>
      expect(authApi.login).toHaveBeenCalledWith("ray", "password", undefined),
    );
    expect(
      screen.getByRole("checkbox", {
        name: "login.hubDisclaimerAccept",
      }),
    ).toBeChecked();
    expect(screen.getByRole("link", { name: /GitHub/ })).toHaveAttribute(
      "href",
      "https://github.com/agentscope-ai/QwenPaw",
    );
  });

  it("clears local credentials and uses the selected domain source", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: true,
      mode: "hub",
      auth_sources: ["local", "ad"],
    });
    vi.mocked(authApi.login).mockResolvedValue({
      token: "domain-token",
      username: "ray@example.test",
    });
    render(<LoginPage />);

    const domainOption = await screen.findByRole("radio", {
      name: "login.domainAccount",
    });
    fireEvent.change(screen.getByPlaceholderText("login.usernamePlaceholder"), {
      target: { value: "operator" },
    });
    fireEvent.change(screen.getByPlaceholderText("login.passwordPlaceholder"), {
      target: { value: "local-password" },
    });
    fireEvent.click(domainOption);
    expect(domainOption).toBeChecked();
    expect(screen.getByLabelText("login.domainUsername")).toHaveValue("");
    expect(screen.getByLabelText("login.domainPassword")).toHaveValue("");

    fireEvent.change(screen.getByLabelText("login.domainUsername"), {
      target: { value: "ray@example.test" },
    });
    fireEvent.change(screen.getByLabelText("login.domainPassword"), {
      target: { value: "domain-password" },
    });
    fireEvent.click(screen.getByRole("button", { name: "login.submit" }));
    expect(authApi.login).not.toHaveBeenCalled();
    await acceptHubTerms();
    await waitFor(() =>
      expect(authApi.login).toHaveBeenCalledWith(
        "ray@example.test",
        "domain-password",
        "ad",
      ),
    );
    expect(localStorage.getItem("qwenpaw_auth_token")).toBe("domain-token");
  });

  it("preselects AD for a Hub domain sign-in shortcut", async () => {
    searchParams.set("auth_source", "ad");
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: true,
      mode: "hub",
      auth_sources: ["local", "ad"],
    });
    render(<LoginPage />);

    expect(
      await screen.findByRole("radio", { name: "login.domainAccount" }),
    ).toBeChecked();
  });

  it("uses domain sign-in on an empty AD-managed Hub", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: false,
      bootstrap_required: false,
      registration_enabled: false,
      registration_mode: "closed",
      mode: "hub",
      auth_sources: ["ad"],
    });
    vi.mocked(authApi.login).mockResolvedValue({
      token: "domain-token",
      username: "member@example.test",
    });
    render(<LoginPage />);

    fireEvent.change(await screen.findByLabelText("login.domainUsername"), {
      target: { value: "member@example.test" },
    });
    fireEvent.change(screen.getByLabelText("login.domainPassword"), {
      target: { value: "domain-password" },
    });
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    expect(screen.queryByText("login.firstUserHint")).not.toBeInTheDocument();
    expect(screen.queryByText("login.createAccount")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "login.submit" }));
    await acceptHubTerms();
    await waitFor(() =>
      expect(authApi.login).toHaveBeenCalledWith(
        "member@example.test",
        "domain-password",
        "ad",
      ),
    );
    expect(authApi.register).not.toHaveBeenCalled();
  });

  it("does not change the standard app login", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: true,
    });

    render(<LoginPage />);

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "login.submit" }),
      ).toBeEnabled(),
    );
    expect(
      screen.queryByRole("radio", { name: "login.domainAccount" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("login.hubDisclaimerTitle"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "login.switchLanguage" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "login.submit" })).toBeEnabled();
  });
});
