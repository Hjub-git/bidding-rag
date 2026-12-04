package com.bidding.service;

import com.bidding.dto.LoginRequest;
import com.bidding.vo.LoginVO;

public interface AuthService {

    LoginVO login(LoginRequest request);
}
