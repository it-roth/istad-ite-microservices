package kh.edu.istad.platform.iam.domain.usecase;

import kh.edu.istad.platform.iam.domain.port.out.UserRepository;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

@Component
@Slf4j
@RequiredArgsConstructor
public class VerifyTwoFactorOtpUseCase {

    private final UserRepository userRepository;

    public boolean execute(String username, String email, String code) {
        boolean valid = SendTwoFactorOtpUseCase.verifyCode(username, email, code);
        if (valid) {
            try {
                String identifier = (username != null && !username.isBlank()) ? username : email;
                if (identifier != null && !identifier.isBlank()) {
                    userRepository.findByUsernameOrEmail(identifier).ifPresent(user -> {
                        userRepository.updateTwoFactorEnabled(user.getId().value(), true);
                        log.info("Automatically marked 2FA as enabled in DB for user: {}", identifier);
                    });
                }
            } catch (Exception e) {
                log.warn("Could not auto-enable twoFactorEnabled in DB on OTP verification: {}", e.getMessage());
            }
        }
        return valid;
    }
}
