import { Canvas } from '@react-three/fiber';
import { useEffect, useState } from 'react';

import type { MicReactiveRef } from '@/features/microphone/hooks/use-mic-reactive';
import { useReactiveShaderUniforms } from '@/features/playback/hooks/use-reactive-shader-uniforms';
import { shaderRenderScale } from '@/features/playback/lib/shader-render-scale';

import { shaders, vertexShader } from './shaders';

type ShaderVisualizerProps = {
  shaderIndex: number;
  isPlaying: boolean;
  customFragment?: string;
  reactiveRef?: MicReactiveRef;
  className?: string;
  onReady?: () => void;
};

const ShaderQuad = ({
  shaderIndex,
  isPlaying,
  customFragment,
  reactiveRef,
}: ShaderVisualizerProps) => {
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

const windowRenderScale = () => shaderRenderScale(window.innerWidth, window.innerHeight);

function useShaderRenderScale(): number {
  const [scale, setScale] = useState(windowRenderScale);

  useEffect(() => {
    const onResize = () => setScale(windowRenderScale());
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  return scale;
}

// While paused (or before the song starts) the shader's clocks stand still, so
// render on demand instead of redrawing the same full-screen frame 60 times a
// second on the GPU. Large windows render at a reduced pixel ratio (see
// shaderRenderScale) and the browser upscales the canvas.
export const ShaderVisualizer = ({
  className = 'fixed inset-0',
  onReady,
  ...props
}: ShaderVisualizerProps) => {
  const renderScale = useShaderRenderScale();

  return (
    <div className={className}>
      <Canvas
        flat
        dpr={renderScale}
        gl={GL_OPTIONS}
        frameloop={props.isPlaying ? 'always' : 'demand'}
        onCreated={() => requestAnimationFrame(() => onReady?.())}
      >
        <ShaderQuad {...props} />
      </Canvas>
    </div>
  );
};
