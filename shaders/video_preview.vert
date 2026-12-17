#version 440

layout(location = 0) in vec2 inPos;
layout(location = 1) in vec2 inUv;

layout(location = 0) out vec2 vUv;

layout(std140, binding = 0) uniform FrameParams {
    vec4 uvScaleOffset;   // xy = scale, zw = offset (used for aspect-ratio letterbox / pan-zoom)
    vec4 params;          // x = mode (0=R8 grayscale, 1=RGBA8), y = hasFrame (0/1), z = unused, w = unused
} ubo;

void main() {
    vUv = inUv * ubo.uvScaleOffset.xy + ubo.uvScaleOffset.zw;
    gl_Position = vec4(inPos, 0.0, 1.0);
}
