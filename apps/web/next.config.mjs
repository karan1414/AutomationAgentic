const origin = new URL(process.env.API_ORIGIN || 'http://127.0.0.1:8000').origin;

export default {
  output: 'standalone',
  poweredByHeader: false,
  devIndicators: false,
  logging: { incomingRequests: { ignore: [/^\/api\/v1\//] } },
  async rewrites() {
    return [{ source: '/api/v1/:path*', destination: origin + '/api/v1/:path*' }];
  },
  async headers() {
    return [
      {
        source: '/:path*',
        headers: [
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'Referrer-Policy', value: 'no-referrer' },
          { key: 'X-Content-Type-Options', value: 'nosniff' },
        ],
      },
    ];
  },
};
