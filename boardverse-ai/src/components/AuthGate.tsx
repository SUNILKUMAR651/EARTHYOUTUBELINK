"use client";

import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  LogIn,
  Mail,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  UserPlus,
} from "lucide-react";
import {
  ApiError,
  getPasswordRecoveryCapabilities,
  loginAccount,
  registerAccount,
  requestForgotPassword,
  submitResetPassword,
  verifyResetOtp,
  type AuthSessionResponse,
  type BackendConnectionState,
  type PasswordRecoveryCapabilities,
} from "@/lib/api";

interface AuthGateProps {
  backendConnection: BackendConnectionState;
  sessionNotice?: string | null;
  onAuthenticated: (session: AuthSessionResponse) => void;
  onRetryBackend: () => void;
}

type AuthMode = "login" | "register" | "forgot" | "verify-otp" | "reset";

interface PasswordInputProps {
  id: string;
  label: string;
  value: string;
  onChange: (next: string) => void;
  autoComplete: string;
  placeholder?: string;
  hint?: string;
}

function PasswordInput({
  id,
  label,
  value,
  onChange,
  autoComplete,
  placeholder = "••••••••",
  hint,
}: PasswordInputProps) {
  const [visible, setVisible] = useState(false);

  return (
    <div>
      <label htmlFor={id} className="block text-xs font-medium text-slate-300 mb-1.5">
        {label} {hint && <span className="text-slate-500">{hint}</span>}
      </label>
      <div className="relative flex items-center">
        <input
          id={id}
          type={visible ? "text" : "password"}
          required
          autoComplete={autoComplete}
          placeholder={placeholder}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          className="w-full rounded-xl border border-slate-700 bg-slate-950/90 pl-3.5 pr-11 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-blue-500 focus:outline-none"
        />
        <button
          type="button"
          onClick={() => setVisible((prev) => !prev)}
          aria-label={visible ? `Hide ${label}` : `Show ${label}`}
          aria-pressed={visible}
          className="absolute right-1.5 inline-flex h-9 w-9 items-center justify-center rounded-lg text-slate-400 hover:bg-slate-800/80 hover:text-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 transition-colors"
        >
          {visible ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
        </button>
      </div>
    </div>
  );
}

function formatTimer(seconds: number): string {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function AuthGate({
  backendConnection,
  sessionNotice,
  onAuthenticated,
  onRetryBackend,
}: AuthGateProps) {
  const [mode, setMode] = useState<AuthMode>("login");

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [otpDigits, setOtpDigits] = useState<string[]>(["", "", "", "", "", ""]);
  const [resetSessionToken, setResetSessionToken] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [resendingOtp, setResendingOtp] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [recoveryCaps, setRecoveryCaps] = useState<PasswordRecoveryCapabilities | null>(null);
  const [cooldownLeft, setCooldownLeft] = useState(0);
  const [otpExpiryLeft, setOtpExpiryLeft] = useState(0);

  const otpInputRefs = useRef<Array<HTMLInputElement | null>>([]);

  useEffect(() => {
    if (mode !== "forgot" && mode !== "verify-otp") return;
    const controller = new AbortController();
    getPasswordRecoveryCapabilities(controller.signal)
      .then((caps) => {
        if (!controller.signal.aborted) setRecoveryCaps(caps);
      })
      .catch(() => {});
    return () => controller.abort();
  }, [mode]);

  useEffect(() => {
    if (cooldownLeft <= 0) return;
    const t = setTimeout(() => setCooldownLeft((c) => Math.max(0, c - 1)), 1000);
    return () => clearTimeout(t);
  }, [cooldownLeft]);

  useEffect(() => {
    if (mode !== "verify-otp" || otpExpiryLeft <= 0) return;
    const t = setTimeout(() => setOtpExpiryLeft((c) => Math.max(0, c - 1)), 1000);
    return () => clearTimeout(t);
  }, [mode, otpExpiryLeft]);

  const clearFeedback = () => {
    setError(null);
    setSuccessMessage(null);
  };

  const switchMode = (next: AuthMode) => {
    if (next === "login" || next === "register") {
      setOtpDigits(["", "", "", "", "", ""]);
      setResetSessionToken("");
      setOtpExpiryLeft(0);
    }
    setMode(next);
    clearFeedback();
  };

  const handleOtpDigitChange = (index: number, raw: string) => {
    const cleaned = raw.replace(/\D/g, "");
    if (!cleaned) {
      setOtpDigits((prev) => {
        const next = [...prev];
        next[index] = "";
        return next;
      });
      return;
    }

    if (cleaned.length > 1) {
      const chars = cleaned.slice(0, 6).split("");
      setOtpDigits((prev) => {
        const next = [...prev];
        for (let i = 0; i < 6; i += 1) {
          next[i] = chars[i] ?? "";
        }
        return next;
      });
      const targetIdx = Math.min(5, chars.length - 1);
      otpInputRefs.current[targetIdx]?.focus();
      return;
    }

    setOtpDigits((prev) => {
      const next = [...prev];
      next[index] = cleaned;
      return next;
    });
    if (index < 5) {
      otpInputRefs.current[index + 1]?.focus();
    }
  };

  const handleOtpKeyDown = (index: number, e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Backspace" && !otpDigits[index] && index > 0) {
      otpInputRefs.current[index - 1]?.focus();
    } else if (e.key === "ArrowLeft" && index > 0) {
      e.preventDefault();
      otpInputRefs.current[index - 1]?.focus();
    } else if (e.key === "ArrowRight" && index < 5) {
      e.preventDefault();
      otpInputRefs.current[index + 1]?.focus();
    }
  };

  const handleOtpPaste = (e: React.ClipboardEvent<HTMLInputElement>) => {
    const pasted = e.clipboardData.getData("text").replace(/\D/g, "").slice(0, 6);
    if (!pasted) return;
    e.preventDefault();
    const chars = pasted.split("");
    setOtpDigits(["", "", "", "", "", ""].map((_, i) => chars[i] ?? ""));
    const targetIdx = Math.min(5, Math.max(0, chars.length - 1));
    otpInputRefs.current[targetIdx]?.focus();
  };

  const handleResendOtp = async () => {
    if (cooldownLeft > 0 || resendingOtp || !email.trim()) return;
    clearFeedback();
    setResendingOtp(true);
    try {
      const res = await requestForgotPassword(email.trim());
      setOtpDigits(["", "", "", "", "", ""]);
      setCooldownLeft(res.cooldown_seconds || 60);
      setOtpExpiryLeft(res.otp_ttl_seconds || 300);
      setSuccessMessage(res.message);
      otpInputRefs.current[0]?.focus();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to resend verification code right now."
      );
    } finally {
      setResendingOtp(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearFeedback();

    if (mode === "login") {
      if (!email.trim() || !password) {
        setError("Email and password are required.");
        return;
      }
      setSubmitting(true);
      try {
        const session = await loginAccount({ email: email.trim(), password });
        onAuthenticated(session);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Unable to reach authentication service.");
      } finally {
        setSubmitting(false);
      }
      return;
    }

    if (mode === "register") {
      if (!email.trim() || !password) {
        setError("Email and password are required.");
        return;
      }
      if (password.length < 8) {
        setError("Password must be at least 8 characters long.");
        return;
      }
      if (password !== confirmPassword) {
        setError("Password and confirm password do not match.");
        return;
      }
      setSubmitting(true);
      try {
        const session = await registerAccount({
          email: email.trim(),
          password,
          full_name: fullName.trim(),
        });
        onAuthenticated(session);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Unable to reach authentication service.");
      } finally {
        setSubmitting(false);
      }
      return;
    }

    if (mode === "forgot") {
      if (!email.trim()) {
        setError("Enter your registered email address.");
        return;
      }
      if (cooldownLeft > 0) {
        setError(`Please wait ${cooldownLeft}s before requesting another OTP.`);
        return;
      }
      setSubmitting(true);
      try {
        const res = await requestForgotPassword(email.trim());
        setOtpDigits(["", "", "", "", "", ""]);
        setResetSessionToken("");
        setCooldownLeft(res.cooldown_seconds || 60);
        setOtpExpiryLeft(res.otp_ttl_seconds || 300);
        setMode("verify-otp");
        setSuccessMessage(res.message);
      } catch (err) {
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to send OTP verification email right now."
        );
      } finally {
        setSubmitting(false);
      }
      return;
    }

    if (mode === "verify-otp") {
      const otpCode = otpDigits.join("");
      if (!/^\d{6}$/.test(otpCode)) {
        setError("Enter all 6 digits from your verification email.");
        return;
      }
      setSubmitting(true);
      try {
        const verified = await verifyResetOtp({
          email: email.trim(),
          otp: otpCode,
        });
        setResetSessionToken(verified.reset_session_token);
        setPassword("");
        setConfirmPassword("");
        setOtpDigits(["", "", "", "", "", ""]);
        setMode("reset");
        setSuccessMessage(verified.message);
      } catch (err) {
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to verify OTP. Check your code or request a new OTP."
        );
      } finally {
        setSubmitting(false);
      }
      return;
    }

    // mode === "reset" (strictly gated on OTP-verified single-use reset session)
    if (!resetSessionToken.trim()) {
      setMode("forgot");
      setError("Verify your 6-digit email OTP first to unlock password reset.");
      return;
    }
    if (password.length < 8) {
      setError("New password must be at least 8 characters long.");
      return;
    }
    if (password !== confirmPassword) {
      setError("New password and confirm password do not match.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await submitResetPassword({
        reset_session_token: resetSessionToken,
        new_password: password,
        confirm_password: confirmPassword,
      });
      setPassword("");
      setConfirmPassword("");
      setOtpDigits(["", "", "", "", "", ""]);
      setResetSessionToken("");
      setOtpExpiryLeft(0);
      setMode("login");
      setSuccessMessage(res.message);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to reset password. Request a new OTP and try again."
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen overflow-x-hidden bg-[#040711] text-slate-100 flex items-center justify-center p-4 sm:p-6">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-[#0b1122] p-5 sm:p-8 shadow-2xl shadow-black/60 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-violet-600 to-blue-600 shadow-lg shadow-violet-950/50">
              <Sparkles className="h-5 w-5 text-white" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-lg font-bold tracking-tight text-white">
                BoardVerse AI
              </h1>
              <p className="truncate text-xs text-slate-400">
                Lecture Board-to-PDF Workspace
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onRetryBackend}
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium ${
              backendConnection.status === "connected"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                : backendConnection.status === "checking"
                ? "border-slate-700 bg-slate-800 text-slate-300"
                : "border-amber-500/30 bg-amber-500/10 text-amber-200"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                backendConnection.status === "connected"
                  ? "bg-emerald-400"
                  : backendConnection.status === "checking"
                  ? "bg-slate-400 animate-pulse"
                  : "bg-amber-400"
              }`}
            />
            <span>
              {backendConnection.status === "connected"
                ? "API Online"
                : backendConnection.status === "checking"
                ? "Checking"
                : "API Offline"}
            </span>
          </button>
        </div>

        {mode === "login" || mode === "register" ? (
          <div className="grid grid-cols-2 gap-1 rounded-xl border border-slate-800 bg-slate-950/70 p-1">
            <button
              type="button"
              onClick={() => switchMode("login")}
              className={`flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition-colors ${
                mode === "login"
                  ? "bg-blue-600 text-white"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <LogIn className="h-3.5 w-3.5" />
              <span>Sign In</span>
            </button>
            <button
              type="button"
              onClick={() => switchMode("register")}
              className={`flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition-colors ${
                mode === "register"
                  ? "bg-violet-600 text-white"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <UserPlus className="h-3.5 w-3.5" />
              <span>Create Account</span>
            </button>
          </div>
        ) : (
          <div className="flex items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/70 px-3.5 py-2.5">
            <div className="flex items-center gap-2 text-xs font-semibold text-white">
              {mode === "verify-otp" ? (
                <ShieldCheck className="h-4 w-4 text-violet-400" />
              ) : (
                <KeyRound className="h-4 w-4 text-violet-400" />
              )}
              <span>
                {mode === "forgot"
                  ? "Forgot Password"
                  : mode === "verify-otp"
                  ? "Verify 6-Digit OTP"
                  : "Set New Password"}
              </span>
            </div>
            <button
              type="button"
              onClick={() => switchMode("login")}
              className="inline-flex items-center gap-1 text-xs font-medium text-blue-300 hover:text-blue-200"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Sign In</span>
            </button>
          </div>
        )}

        {sessionNotice && mode === "login" && (
          <div className="flex items-start gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200">
            <Lock className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <span>{sessionNotice}</span>
          </div>
        )}

        {mode === "forgot" && recoveryCaps && !recoveryCaps.email_delivery_configured && (
          <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-3 text-xs text-amber-100 space-y-1.5">
            <p className="font-semibold text-amber-200">
              Email OTP Delivery Pending Gmail SMTP Configuration
            </p>
            <p className="leading-relaxed text-amber-100/90">
              {recoveryCaps.message}
            </p>
          </div>
        )}

        {successMessage && (
          <div className="flex items-start gap-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
            <span>{successMessage}</span>
          </div>
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-500/35 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <span>{error}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          {mode === "register" && (
            <div>
              <label
                htmlFor="auth-fullname"
                className="block text-xs font-medium text-slate-300 mb-1.5"
              >
                Full Name
              </label>
              <input
                id="auth-fullname"
                type="text"
                autoComplete="name"
                placeholder="e.g. Megha Yadav"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                className="w-full rounded-xl border border-slate-700 bg-slate-950/90 px-3.5 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-blue-500 focus:outline-none"
              />
            </div>
          )}

          {(mode === "login" || mode === "register" || mode === "forgot") && (
            <div>
              <label
                htmlFor="auth-email"
                className="block text-xs font-medium text-slate-300 mb-1.5"
              >
                Email Address
              </label>
              <input
                id="auth-email"
                type="email"
                required
                autoComplete="email"
                placeholder="student@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-xl border border-slate-700 bg-slate-950/90 px-3.5 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-blue-500 focus:outline-none"
              />
            </div>
          )}

          {mode === "verify-otp" && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="text-slate-300 truncate">
                  Code for <strong className="text-white">{email}</strong>
                </span>
                <span
                  className={`font-mono text-[11px] px-2 py-0.5 rounded-full border ${
                    otpExpiryLeft > 0
                      ? "border-violet-500/30 bg-violet-500/10 text-violet-200"
                      : "border-rose-500/30 bg-rose-500/10 text-rose-200"
                  }`}
                >
                  {otpExpiryLeft > 0
                    ? `Expires in ${formatTimer(otpExpiryLeft)}`
                    : "OTP expired"}
                </span>
              </div>

              <div
                className="grid grid-cols-6 gap-2"
                role="group"
                aria-label="6-digit verification code"
              >
                {otpDigits.map((digit, index) => (
                  <input
                    key={index}
                    ref={(el) => {
                      otpInputRefs.current[index] = el;
                    }}
                    id={`auth-otp-${index}`}
                    type="text"
                    inputMode="numeric"
                    autoComplete={index === 0 ? "one-time-code" : "off"}
                    pattern="[0-9]*"
                    maxLength={1}
                    aria-label={`OTP digit ${index + 1}`}
                    value={digit}
                    onChange={(e) => handleOtpDigitChange(index, e.target.value)}
                    onKeyDown={(e) => handleOtpKeyDown(index, e)}
                    onPaste={handleOtpPaste}
                    className="h-11 sm:h-12 w-full rounded-xl border border-slate-700 bg-slate-950/90 text-center font-mono text-base sm:text-lg font-semibold text-white focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/40"
                  />
                ))}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
                <button
                  type="button"
                  onClick={() => switchMode("forgot")}
                  className="text-slate-400 hover:text-slate-200 transition-colors"
                >
                  Change email
                </button>
                <button
                  type="button"
                  disabled={cooldownLeft > 0 || resendingOtp}
                  onClick={handleResendOtp}
                  className="inline-flex items-center gap-1.5 font-medium text-blue-300 hover:text-blue-200 disabled:text-slate-500 disabled:cursor-not-allowed transition-colors"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${resendingOtp ? "animate-spin" : ""}`} />
                  <span>
                    {resendingOtp
                      ? "Resending..."
                      : cooldownLeft > 0
                      ? `Resend OTP in ${cooldownLeft}s`
                      : "Resend OTP"}
                  </span>
                </button>
              </div>
            </div>
          )}

          {(mode === "login" || mode === "register" || mode === "reset") && (
            <PasswordInput
              id="auth-password"
              label={mode === "reset" ? "New Password" : "Password"}
              value={password}
              onChange={setPassword}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              hint={mode !== "login" ? "(min 8 chars)" : undefined}
            />
          )}

          {(mode === "register" || mode === "reset") && (
            <PasswordInput
              id="auth-confirm-password"
              label="Confirm Password"
              value={confirmPassword}
              onChange={setConfirmPassword}
              autoComplete="new-password"
            />
          )}

          {mode === "login" && (
            <div className="flex items-center justify-end">
              <button
                type="button"
                onClick={() => switchMode("forgot")}
                className="text-xs font-medium text-blue-300 hover:text-blue-200 transition-colors"
              >
                Forgot Password?
              </button>
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || (mode === "forgot" && cooldownLeft > 0)}
            className="w-full flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-4 py-2.5 text-sm font-semibold text-white shadow-lg shadow-violet-950/40 hover:from-violet-500 hover:to-blue-500 disabled:opacity-60 transition-all"
          >
            {mode === "login" ? (
              <>
                <LogIn className="h-4 w-4" />
                <span>{submitting ? "Signing in..." : "Sign In"}</span>
              </>
            ) : mode === "register" ? (
              <>
                <UserPlus className="h-4 w-4" />
                <span>{submitting ? "Creating account..." : "Create Account"}</span>
              </>
            ) : mode === "forgot" ? (
              <>
                <Mail className="h-4 w-4" />
                <span>
                  {submitting
                    ? "Sending 6-Digit OTP..."
                    : cooldownLeft > 0
                    ? `Resend Available in ${cooldownLeft}s`
                    : "Send 6-Digit OTP"}
                </span>
              </>
            ) : mode === "verify-otp" ? (
              <>
                <ShieldCheck className="h-4 w-4" />
                <span>{submitting ? "Verifying OTP..." : "Verify 6-Digit OTP"}</span>
              </>
            ) : (
              <>
                <KeyRound className="h-4 w-4" />
                <span>{submitting ? "Updating Password..." : "Update Password"}</span>
              </>
            )}
          </button>
        </form>
      </div>
    </div>
  );
}
