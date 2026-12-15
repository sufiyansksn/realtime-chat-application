import { useState, useEffect } from "react";
import "./Login.css";
import "./ForgotPassword.css";
import {
    requestPasswordResetOtp,
    verifyPasswordResetOtp,
    confirmPasswordReset,
} from "../services/passwordReset";
import { errorMessage } from "../services/api";

const RESEND_SECONDS = 60;

// Three steps: "email" -> "otp" - "password"
function ForgotPassword({ onBack, onSuccess }) {

    const [step, setStep] = useState("email");

    const [email, setEmail] = useState("");
    const [otp, setOtp] = useState("");
    const [resetToken, setResetToken] = useState("");
    const [newPassword, setNewPassword] = useState("");
    const [confirmPassword, setConfirmPassword] = useState("");

    const [error, setError] = useState("");
    const [info, setInfo] = useState("");
    const [isSubmitting, setIsSubmitting] = useState(false);
    const [secondsLeft, setSecondsLeft] = useState(0);


    // Counts the resend cooldown down, one second at a time.
    useEffect(() => {
        if (secondsLeft <= 0) return;

        const timer = setTimeout(() => setSecondsLeft((s) => s - 1), 1000);

        return () => clearTimeout(timer);
    }, [secondsLeft]);


    // Runs one API step with a shared loading + error handling.
    const run = async (action) => {
        setError("");
        setInfo("");
        setIsSubmitting(true);

        try {
            await action();
        } catch (err) {
            setError(errorMessage(err));
        } finally {
            setIsSubmitting(false);
        }
    };


    const handleSendCode = (event) => {
        event.preventDefault();

        run(async () => {
            await requestPasswordResetOtp(email.trim());

            setSecondsLeft(RESEND_SECONDS);
            setStep("otp");
            setInfo("If an account exists for this email, we sent a 6-digit code.");
        });
    };


    const handleResend = () => {
        if (secondsLeft > 0) return;

        run(async () => {
            await requestPasswordResetOtp(email.trim());

            setOtp("");
            setSecondsLeft(RESEND_SECONDS);
            setInfo("A new code has been sent. The old code no longer works.");
        });
    };


    const handleVerifyCode = (event) => {
        event.preventDefault();

        run(async () => {
            const data = await verifyPasswordResetOtp(email.trim(), otp);

            setResetToken(data.reset_token);
            setStep("password");
        });
    };


    const handleResetPassword = (event) => {
        event.preventDefault();

        if (newPassword !== confirmPassword) {
            setError("Passwords do not match.");
            return;
        }

        run(async () => {
            await confirmPasswordReset({
                email: email.trim(),
                resetToken,
                newPassword,
                confirmPassword,
            });

            onSuccess();
        });
    };


    const headings = {
        email: [
            "Forgot password?",
            "Enter your email and we'll send you a 6-digit code.",
        ],
        otp: [
            "Check your email",
            `Enter the code we sent to ${email.trim()}`,
        ],
        password: [
            "Set a new password",
            "Choose a strong password you haven't used before.",
        ],
    };


    return (
        <div className="login-page">

            <div className="login-container">

                <div className="login-heading">
                    <h1>{headings[step][0]}</h1>
                    <p>{headings[step][1]}</p>
                </div>

                {info && <p className="login-success">{info}</p>}

                {error && <p className="login-error">{error}</p>}

                {step === "email" && (
                    <form className="login-form" onSubmit={handleSendCode}>

                        <div className="login-input-group">
                            <input
                                type="email"
                                placeholder="Email Address"
                                value={email}
                                autoComplete="email"
                                required
                                autoFocus
                                onChange={(e) => setEmail(e.target.value)}
                            />
                        </div>

                        <button
                            type="submit"
                            className="login-button"
                            disabled={isSubmitting}
                        >
                            {isSubmitting ? "Sending..." : "Send Code"}
                        </button>

                    </form>
                )}

                {step === "otp" && (
                    <form className="login-form" onSubmit={handleVerifyCode}>

                        <div className="login-input-group">
                            <input
                                className="otp-input"
                                type="text"
                                inputMode="numeric"
                                autoComplete="one-time-code"
                                maxLength={6}
                                placeholder="••••••"
                                value={otp}
                                required
                                autoFocus
                                onChange={(e) =>
                                    setOtp(e.target.value.replace(/\D/g, ""))
                                }
                            />
                        </div>

                        <button
                            type="submit"
                            className="login-button"
                            disabled={isSubmitting || otp.length !== 6}
                        >
                            {isSubmitting ? "Verifying..." : "Verify Code"}
                        </button>

                        <div className="forgot-password otp-resend">
                            <button
                                type="button"
                                onClick={handleResend}
                                disabled={secondsLeft > 0 || isSubmitting}
                            >
                                {secondsLeft > 0
                                    ? `Resend code in ${secondsLeft}s`
                                    : "Resend code"}
                            </button>
                        </div>

                    </form>
                )}

                {step === "password" && (
                    <form className="login-form" onSubmit={handleResetPassword}>

                        <div className="login-input-group">
                            <input
                                type="password"
                                placeholder="New password"
                                value={newPassword}
                                autoComplete="new-password"
                                required
                                autoFocus
                                onChange={(e) => setNewPassword(e.target.value)}
                            />
                        </div>

                        <div className="login-input-group">
                            <input
                                type="password"
                                placeholder="Confirm new password"
                                value={confirmPassword}
                                autoComplete="new-password"
                                required
                                onChange={(e) => setConfirmPassword(e.target.value)}
                            />
                        </div>

                        <button
                            type="submit"
                            className="login-button"
                            disabled={isSubmitting}
                        >
                            {isSubmitting ? "Saving..." : "Reset Password"}
                        </button>

                    </form>
                )}

                <div className="login-register-link">
                    <button type="button" onClick={onBack}>
                        ← Back to Sign In
                    </button>
                </div>

            </div>

        </div>
    );
}

export default ForgotPassword;
