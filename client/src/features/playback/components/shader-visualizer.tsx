import { lazy, Suspense, useEffect, useState } from 'react';

import type { MicReactiveRef } from '@/features/microphone/hooks/use-mic-reactive';
import { shaderRenderScale } from '@/features/playback/lib/shader-render-scale';

// three.js and react-three-fiber are most of the playback screen's code; video
// and image backgrounds never need them.
const ShaderCanvas = lazy(async () => ({
  default: (await import('./shader-canvas')).ShaderCanvas,
}));

type ShaderVisualizerProps = {
  shaderIndex: number;
  isPlaying: boolean;
  customFragment?: string;
  reactiveRef?: MicReactiveRef;
  className?: string;
  onReady?: () => void;
};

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
  ...props
}: ShaderVisualizerProps) => {
  const renderScale = useShaderRenderScale();

  return (
    <div className={className}>
      <Suspense fallback={null}>
        <ShaderCanvas renderScale={renderScale} {...props} />
      </Suspense>
    </div>
  );
};
