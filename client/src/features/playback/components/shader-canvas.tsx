import { Canvas } from '@react-three/fiber';

import type { MicReactiveRef } from '@/features/microphone/hooks/use-mic-reactive';
import { useReactiveShaderUniforms } from '@/features/playback/hooks/use-reactive-shader-uniforms';

import { shaders, vertexShader } from './shaders';

export type ShaderCanvasProps = {
  shaderIndex: number;
  isPlaying: boolean;
  customFragment?: string;
  reactiveRef?: MicReactiveRef;
  renderScale: number;
  onReady?: () => void;
};

type ShaderQuadProps = Omit<ShaderCanvasProps, 'renderScale' | 'onReady'>;

const ShaderQuad = ({ shaderIndex, isPlaying, customFragment, reactiveRef }: ShaderQuadProps) => {
  const fragmentShader = customFragment ?? shaders[shaderIndex].fragmentShader;
  const uniforms = useReactiveShaderUniforms(reactiveRef, isPlaying);

  return (
    <mesh>
      <planeGeometry args={[2, 2]} />
      <shaderMaterial
        key={typeof customFragment === 'string' && customFragment !== '' ? 'custom' : shaderIndex}
        vertexShader={vertexShader}
        fragmentShader={fragmentShader}
        uniforms={uniforms}
      />
    </mesh>
  );
};

// One full-screen quad has no geometry edges to smooth, so multisampling only
// costs a 4x framebuffer and a resolve pass per frame.
const GL_OPTIONS = { antialias: false } as const;

/**
 * The three.js part of {@link ShaderVisualizer}, in its own module so three.js
 * and react-three-fiber load only when a shader background is shown.
 */
export const ShaderCanvas = ({ renderScale, onReady, ...props }: ShaderCanvasProps) => (
  <Canvas
    flat
    dpr={renderScale}
    gl={GL_OPTIONS}
    frameloop={props.isPlaying ? 'always' : 'demand'}
    onCreated={() => requestAnimationFrame(() => onReady?.())}
  >
    <ShaderQuad {...props} />
  </Canvas>
);
