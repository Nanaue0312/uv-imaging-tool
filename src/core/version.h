#pragma once

#include <string_view>

namespace uv::core {

inline constexpr std::string_view kAppVersion = UV_APP_VERSION_STR;
inline constexpr std::string_view kAppGitSha = UV_APP_GIT_SHA_STR;

}  // namespace uv::core
