import axios from "axios";
import { API_BASE } from "./config";

// These endpoints are public (the user is logged out), so plain axios is used
// instead of the logged-in client from api.js.

export const requestPasswordResetOtp = async (email) => {
    const response = await axios.post(
        `${API_BASE}/auth/password-reset/request/`,
        { email }
    );

    return response.data;
};

// Returns { reset_token }
export const verifyPasswordResetOtp = async (email, otp) => {
    const response = await axios.post(
        `${API_BASE}/auth/password-reset/verify/`,
        { email, otp }
    );

    return response.data;
};

export const confirmPasswordReset = async ({
    email,
    resetToken,
    newPassword,
    confirmPassword,
}) => {
    const response = await axios.post(
        `${API_BASE}/auth/password-reset/confirm/`,
        {
            email,
            reset_token: resetToken,
            new_password: newPassword,
            confirm_password: confirmPassword,
        }
    );

    return response.data;
};