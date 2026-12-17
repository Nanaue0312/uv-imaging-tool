#version 440

layout(location = 0) in vec2 vUv;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform FrameParams {
    vec4 uvScaleOffset;
    vec4 params;          // x = mode (0=R8 grayscale, 1=RGBA8), y = hasFrame (0/1)
} ubo;

layout(binding = 1) uniform sampler2D frameTex;

void main() {
    // Dark slate background (#0f172a) outside active video area or when idle
    const vec4 bgColor = vec4(0.0588, 0.0902, 0.1647, 1.0);

    if (ubo.params.y < 0.5 || vUv.x < 0.0 || vUv.x > 1.0 || vUv.y < 0.0 || vUv.y > 1.0) {
        fragColor = bgColor;
        return;
    }

    vec4 sampleVal = texture(frameTex, vUv);
    if (ubo.params.x < 0.5) {
        float luma = sampleVal.r;
        fragColor = vec4(luma, luma, luma, 1.0);
    } else {
        fragColor = vec4(sampleVal.rgb, 1.0);
    }
}
