#version 440

layout(location = 0) in vec2 vUv;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform CanvasParams {
    vec4 uvScaleOffset;   // xy = scale, zw = offset for pan/zoom
    vec4 params;          // x = hasImage, y = showOverlay, z = overlayOpacity, w = displayEnhance
    vec4 stretch;         // x = loNorm, y = invRange, z = gamma, w = unused
} ubo;

layout(binding = 1) uniform sampler2D baseTex;
layout(binding = 2) uniform sampler2D maskTex;

void main() {
    const vec4 bgColor = vec4(0.1255, 0.1255, 0.1255, 1.0); // #202020

    if (ubo.params.x < 0.5 || vUv.x < 0.0 || vUv.x > 1.0 || vUv.y < 0.0 || vUv.y > 1.0) {
        fragColor = bgColor;
        return;
    }

    vec3 baseRgb = texture(baseTex, vUv).rgb;
    if (ubo.params.w > 0.5) {
        baseRgb = clamp((baseRgb - vec3(ubo.stretch.x)) * ubo.stretch.y, 0.0, 1.0);
        if (abs(ubo.stretch.z - 1.0) > 0.001) {
            baseRgb = pow(baseRgb, vec3(ubo.stretch.z));
        }
    }
    if (ubo.params.y > 0.5) {
        vec4 overlay = texture(maskTex, vUv);
        float alpha = clamp(overlay.a * ubo.params.z, 0.0, 1.0);
        baseRgb = mix(baseRgb, overlay.rgb, alpha);
    }

    fragColor = vec4(baseRgb, 1.0);
}
