/**
 * The public IPv4 address of the app's server, which sends every request signed with a user's exchange key: balance
 * reads, reconciliation and orders. A user restricts their key to it at the exchange; with any other address the
 * exchange refuses those requests. It is no secret: the webhook's host name already resolves to it. The exchanges'
 * API hosts publish no IPv6 address, so the server reaches them over IPv4 and this one address is enough.
 */
export const SERVER_IP = "159.195.148.136";
